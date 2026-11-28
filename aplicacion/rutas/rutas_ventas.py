"""Cajas: registran cada venta en MongoDB al momento, en el cluster asignado al cliente (g.cluster)."""
from bson import ObjectId
from flask import Blueprint, g, jsonify
from pymongo import ReturnDocument

from aplicacion.comun import textos_legibles as textos
from aplicacion.comun import validaciones
from aplicacion.conexiones.conexion_mongo import coleccion_productos, coleccion_ventas
from aplicacion.comun.datos_fijos import CAJAS_POR_SUCURSAL, SUCURSALES
from aplicacion.clusters.peticion_actual import anotar_cluster_en_respuesta, asignar_cluster, cliente_de_la_peticion, cuerpo_json

rutas_ventas = Blueprint("ventas", __name__, url_prefix="/api/ventas")
rutas_ventas.before_request(asignar_cluster)
rutas_ventas.after_request(anotar_cluster_en_respuesta)

MAXIMO_DE_RENGLONES = 50
SUCURSAL_POR_ID = {sucursal["id"]: sucursal for sucursal in SUCURSALES}


def venta_para_respuesta(documento):
    return {
        "id": str(documento["_id"]), "folio": textos.folio(documento["_id"]), "sucursalId": documento["sucursalId"],
        "sucursal": documento["sucursalNombre"], "caja": documento["caja"], "cajero": documento["cajero"],
        "articulos": textos.total_de_piezas(documento["items"]), "items": documento["items"], "total": documento["total"],
        "metodoPago": documento["metodoPago"], "recibido": documento["recibido"], "cambio": documento["cambio"], "fecha": documento["fecha"],
    }


def errores_en_campos(errores):
    return jsonify(error="Revisa los datos marcados.", campos=errores), 400


@rutas_ventas.get("")
def ultimas_ventas():
    documentos = coleccion_ventas(g.cluster).find().sort("fecha", -1).limit(15)
    return jsonify([venta_para_respuesta(documento) for documento in documentos])


def validar_venta(datos):
    """Devuelve (datos_limpios, renglones, errores). El precio NO se toma del cliente: se lee de la base."""
    errores = {}
    sucursal = SUCURSAL_POR_ID.get(datos.get("sucursalId"))
    if not sucursal:
        errores["sucursalId"] = "Elige una sucursal."
    caja = validaciones.entero(datos.get("caja"), 1, CAJAS_POR_SUCURSAL)
    if caja is None:
        errores["caja"] = "Elige una caja."
    cajero = validaciones.solo_letras(datos.get("cajero"), 3, 40)
    if not cajero:
        errores["cajero"] = "Escribe el nombre del cajero: solo letras, de 3 a 40 caracteres."
    metodo_pago = datos.get("metodoPago") if datos.get("metodoPago") in ("efectivo", "tarjeta") else None
    if not metodo_pago:
        errores["metodoPago"] = "Elige el método de pago."
    telefono = None
    if datos.get("telefono") not in (None, ""):
        telefono = validaciones.digitos_exactos(datos.get("telefono"), 10)
        if not telefono:
            errores["telefono"] = "El teléfono debe tener exactamente 10 dígitos."

    renglones = []
    pedidos = datos.get("items")
    if not isinstance(pedidos, list) or not 1 <= len(pedidos) <= MAXIMO_DE_RENGLONES:
        errores["items"] = f"El ticket debe tener de 1 a {MAXIMO_DE_RENGLONES} productos."
    else:
        vistos = set()
        for pedido in pedidos:
            pedido = pedido if isinstance(pedido, dict) else {}
            id_producto = pedido.get("productoId")
            cantidad = validaciones.entero(pedido.get("cantidad"), 1, 99)
            if not validaciones.es_id_mongo(id_producto) or cantidad is None or id_producto in vistos:
                errores["items"] = "Hay un producto inválido en el ticket (la cantidad debe ser un entero de 1 a 99)."
                break
            vistos.add(id_producto)
            renglones.append({"_id": ObjectId(id_producto), "cantidad": cantidad})
    limpios = {"sucursal": sucursal, "caja": caja, "cajero": cajero, "metodoPago": metodo_pago, "telefono": telefono}
    return limpios, renglones, errores


def regresar_stock(renglones_descontados, cliente):
    """Si una venta no se completa, se devuelve lo que ya se habia descontado."""
    for renglon in renglones_descontados:
        momento = textos.ahora_utc()
        coleccion_productos(g.cluster).update_one(
            {"_id": renglon["_id"]},
            {"$inc": {"stock": renglon["cantidad"]},
             "$set": {"updatedAt": momento, "actualizadoLocal": textos.fecha_local(momento), "actualizadoPor": cliente,
                      "ultimoCambio": textos.ultimo_cambio_devolucion(renglon["cantidad"])}},
        )


@rutas_ventas.post("")
def registrar_venta():
    datos = cuerpo_json()
    limpios, renglones, errores = validar_venta(datos)
    if errores:
        return errores_en_campos(errores)

    productos = coleccion_productos(g.cluster).find({"_id": {"$in": [r["_id"] for r in renglones]}, "deleted": {"$ne": True}})
    producto_por_id = {str(producto["_id"]): producto for producto in productos}
    if len(producto_por_id) != len(renglones):
        return jsonify(error="Un producto del ticket ya no existe. Quítalo e intenta de nuevo."), 409

    total_en_centavos = 0
    articulos_vendidos = []
    for renglon in renglones:
        producto = producto_por_id[str(renglon["_id"])]
        precio_en_centavos = round(producto["precio"] * 100)
        importe_en_centavos = precio_en_centavos * renglon["cantidad"]
        total_en_centavos += importe_en_centavos
        articulos_vendidos.append({
            "productoId": str(renglon["_id"]), "codigo": producto.get("codigo") or "", "nombre": producto["nombre"],
            "precio": precio_en_centavos / 100, "cantidad": renglon["cantidad"], "importe": importe_en_centavos / 100,
        })

    recibido_en_centavos = total_en_centavos
    if limpios["metodoPago"] == "efectivo":
        recibido_en_centavos = validaciones.centavos(datos.get("recibido"), 6)
        if recibido_en_centavos is None:
            return errores_en_campos({"recibido": "Escribe cuánto efectivo recibiste (solo números, máximo 2 decimales)."})
        if recibido_en_centavos < total_en_centavos:
            return errores_en_campos({"recibido": "El efectivo recibido no alcanza para cubrir el total."})

    # Descuenta el stock: cada descuento es atomico y solo ocurre si alcanza
    # (stock >= cantidad), asi dos cajas no pueden vender la misma ultima pieza.
    cliente = cliente_de_la_peticion()
    ahora = textos.ahora_utc()
    id_venta = ObjectId()
    descontados = []
    for renglon in renglones:
        resultado = coleccion_productos(g.cluster).find_one_and_update(
            {"_id": renglon["_id"], "deleted": {"$ne": True}, "stock": {"$gte": renglon["cantidad"]}},
            [{"$set": {
                # Solo el stock: la version protege codigo, nombre y precio, no la existencia.
                "stock": {"$subtract": ["$stock", renglon["cantidad"]]},
                "updatedAt": ahora, "actualizadoLocal": textos.fecha_local(ahora), "actualizadoPor": cliente,
                "ultimoCambio": {"$concat": [
                    f"Venta {textos.folio(id_venta)}: {textos.piezas_vendidas(renglon['cantidad'])}, existencia de ",
                    {"$toString": "$stock"}, " a ", {"$toString": {"$subtract": ["$stock", renglon["cantidad"]]}}, " piezas",
                ]},
            }}],
            projection={"stock": 1},
            return_document=ReturnDocument.AFTER,
        )
        if not resultado:
            regresar_stock(descontados, cliente)
            actual = coleccion_productos(g.cluster).find_one({"_id": renglon["_id"], "deleted": {"$ne": True}})
            nombre = producto_por_id[str(renglon["_id"])]["nombre"]
            mensaje = (f'No hay suficiente stock de "{nombre}": quedan {actual["stock"]}.' if actual
                       else f'"{nombre}" ya no existe. Quítalo del ticket e intenta de nuevo.')
            return jsonify(error=mensaje), 409
        descontados.append(renglon)

    venta = {
        "sucursalId": limpios["sucursal"]["id"], "sucursalNombre": limpios["sucursal"]["nombre"], "caja": limpios["caja"],
        "cajero": limpios["cajero"], "items": articulos_vendidos, "total": total_en_centavos / 100, "metodoPago": limpios["metodoPago"],
        "recibido": recibido_en_centavos / 100, "cambio": (recibido_en_centavos - total_en_centavos) / 100,
        "telefonoCliente": limpios["telefono"], "cliente": cliente,  # quien la registro (encabezado X-Cliente)
        "fecha": ahora, "fechaLocal": textos.fecha_local(ahora),
    }
    venta["descripcion"] = textos.descripcion_venta(venta)
    coleccion_ventas(g.cluster).insert_one({"_id": id_venta, **venta})
    return jsonify(venta_para_respuesta({"_id": id_venta, **venta})), 201
