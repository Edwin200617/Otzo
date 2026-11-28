"""Catalogo de productos: CRUD sobre MongoDB, en el cluster asignado al cliente (g.cluster).

Manejo de concurrencia:
- Codigo, nombre y precio llevan un numero de "version". Para modificarlos o
  borrar el producto, el cliente envia la version que tenia. Si otro ya lo
  cambio, la version no coincide y la API responde 409 en lugar de pisar ese cambio.
- El stock NO usa version: se suma o resta directo en MongoDB, que es atomico.
  Asi una venta o un resurtido no deja "vieja" la version que otro esta editando.
  PATCH /api/productos/<id>/stock {"cantidad": 40} suma 40; {"cantidad": -3} resta 3.
"""
import re

from bson import ObjectId
from flask import Blueprint, g, jsonify, request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from aplicacion.comun import textos_legibles as textos
from aplicacion.comun import validaciones
from aplicacion.conexiones.conexion_mongo import coleccion_operaciones, coleccion_productos
from aplicacion.clusters.peticion_actual import anotar_cluster_en_respuesta, asignar_cluster, cliente_de_la_peticion, cuerpo_json

rutas_productos = Blueprint("productos", __name__, url_prefix="/api/productos")
rutas_productos.before_request(asignar_cluster)
rutas_productos.after_request(anotar_cluster_en_respuesta)

STOCK_MAXIMO = 99999
NO_BORRADO = {"$ne": True}


def producto_para_respuesta(documento):
    return {
        "id": str(documento["_id"]), "codigo": documento.get("codigo") or "", "nombre": documento["nombre"],
        "precio": documento["precio"], "stock": documento["stock"], "version": documento["version"], "updatedAt": documento.get("updatedAt"),
    }


def validar_producto(datos, incluye_stock=True):
    """Devuelve (producto_limpio, None) o (None, errores_por_campo).

    En una modificacion (PUT) el stock no se valida ni se guarda: se cambia con PATCH .../stock.
    """
    errores = {}
    codigo = validaciones.digitos_exactos(datos.get("codigo"), 13)
    if not codigo:
        errores["codigo"] = "El código de barras debe tener exactamente 13 dígitos."
    nombre = validaciones.nombre_producto(datos.get("nombre"), 2, 60)
    if not nombre:
        errores["nombre"] = "El nombre debe tener de 2 a 60 caracteres (letras, números y . , - / %)."
    precio_en_centavos = validaciones.centavos(datos.get("precio"), 5)
    if not precio_en_centavos:
        errores["precio"] = "El precio debe ser un número mayor a 0, máximo 99999.99."
    stock = validaciones.entero(datos.get("stock"), 0, STOCK_MAXIMO) if incluye_stock else None
    if incluye_stock and stock is None:
        errores["stock"] = "El stock debe ser un número entero de 0 a 99999."
    if errores:
        return None, errores
    producto = {"codigo": codigo, "nombre": nombre, "precio": precio_en_centavos / 100}
    if incluye_stock:
        producto["stock"] = stock
    return producto, None


def error_en_campos(errores):
    return jsonify(error="Revisa los datos marcados.", campos=errores), 400


def codigo_repetido():
    return jsonify(error="Ya existe un producto con ese código de barras.", campos={"codigo": "Este código ya está registrado."}), 409


def registrar_operacion(tipo, id_producto, descripcion):
    """Cada cambio al catalogo deja un documento en operaciones, escrito en palabras y con hora local."""
    fecha = textos.ahora_utc()
    coleccion_operaciones(g.cluster).insert_one({
        "tipo": tipo, "descripcion": descripcion, "productoId": str(id_producto),
        "cliente": cliente_de_la_peticion(), "fecha": fecha, "fechaLocal": textos.fecha_local(fecha),
    })


def responder_sin_coincidencia(id_producto):
    """Una escritura con version no encontro nada: o el producto no existe (404) o alguien lo cambio antes (409)."""
    actual = coleccion_productos(g.cluster).find_one({"_id": id_producto, "deleted": NO_BORRADO})
    if not actual:
        return jsonify(error="El producto ya no existe."), 404
    return jsonify(
        error="El producto cambió mientras lo editabas (otro usuario o una venta). Revisa los datos actuales e intenta de nuevo.",
        actual=producto_para_respuesta(actual),
    ), 409


def producto_no_existe():
    return jsonify(error="El producto ya no existe."), 404


@rutas_productos.get("")
def listar_productos():
    documentos = coleccion_productos(g.cluster).find({"deleted": NO_BORRADO}).sort("nombre", 1)
    return jsonify([producto_para_respuesta(documento) for documento in documentos])


@rutas_productos.post("")
def crear_producto():
    producto, errores = validar_producto(cuerpo_json())
    if errores:
        return error_en_campos(errores)
    ahora = textos.ahora_utc()
    documento = {
        **producto, "version": 1, "deleted": False, "createdAt": ahora, "updatedAt": ahora,
        "creadoLocal": textos.fecha_local(ahora), "actualizadoLocal": textos.fecha_local(ahora),
        "actualizadoPor": cliente_de_la_peticion(), "ultimoCambio": textos.ultimo_cambio_alta(producto),
    }
    try:
        id_nuevo = coleccion_productos(g.cluster).insert_one(documento).inserted_id
    except DuplicateKeyError:
        return codigo_repetido()
    registrar_operacion("CREAR", id_nuevo, textos.operacion_alta(documento))
    return jsonify(producto_para_respuesta({**documento, "_id": id_nuevo})), 201


@rutas_productos.put("/<id_texto>")
def modificar_producto(id_texto):
    """Cambia codigo, nombre y precio. Pide la version que el cliente tenia; el stock que venga se ignora."""
    if not validaciones.es_id_mongo(id_texto):
        return producto_no_existe()
    datos = cuerpo_json()
    version = validaciones.entero(datos.get("version"), 1, 999999999)
    if version is None:
        return jsonify(error="Falta la versión del producto."), 400
    producto, errores = validar_producto(datos, incluye_stock=False)
    if errores:
        return error_en_campos(errores)

    id_producto = ObjectId(id_texto)
    filtro = {"_id": id_producto, "version": version, "deleted": NO_BORRADO}
    previo = coleccion_productos(g.cluster).find_one(filtro)
    if not previo:
        return responder_sin_coincidencia(id_producto)
    ahora = textos.ahora_utc()
    try:
        # Solo se escribe si la version sigue siendo la misma (operacion atomica).
        antes = coleccion_productos(g.cluster).find_one_and_update(
            filtro,
            {"$set": {**producto, "updatedAt": ahora, "actualizadoLocal": textos.fecha_local(ahora), "actualizadoPor": cliente_de_la_peticion(),
                      "ultimoCambio": textos.ultimo_cambio_edicion(previo, {**previo, **producto})},
             "$inc": {"version": 1}},
            return_document=ReturnDocument.BEFORE,
        )
    except DuplicateKeyError:
        return codigo_repetido()
    if not antes:
        return responder_sin_coincidencia(id_producto)
    # El stock se toma del documento: pudo cambiar por una venta sin tocar la version.
    actualizado = {**antes, **producto, "version": antes["version"] + 1, "updatedAt": ahora}
    registrar_operacion("ACTUALIZAR", id_producto, textos.operacion_cambio(antes, actualizado))
    return jsonify(producto_para_respuesta(actualizado))


@rutas_productos.patch("/<id_texto>/stock")
def ajustar_stock(id_texto):
    """Suma o resta piezas sin version, en una sola operacion atomica de MongoDB.

    Aunque 30 clientes resurtan o vendan el mismo producto a la vez, cada suma se aplica.
    """
    if not validaciones.es_id_mongo(id_texto):
        return producto_no_existe()
    texto = str(cuerpo_json().get("cantidad", "")).strip()
    cantidad = int(texto) if re.fullmatch(r"-?\d{1,5}", texto) else 0
    if not cantidad:
        return error_en_campos({"cantidad": "La cantidad debe ser un número entero distinto de 0, de -99999 a 99999."})

    id_producto = ObjectId(id_texto)
    ahora = textos.ahora_utc()
    accion = f"Resurtido de {textos.piezas(cantidad)}" if cantidad > 0 else f"Ajuste de -{textos.piezas(-cantidad)}"
    # Solo se aplica si el resultado queda entre 0 y 99999.
    limite_de_stock = {"$lte": STOCK_MAXIMO - cantidad} if cantidad > 0 else {"$gte": -cantidad}
    antes = coleccion_productos(g.cluster).find_one_and_update(
        {"_id": id_producto, "deleted": NO_BORRADO, "stock": limite_de_stock},
        [{"$set": {
            "stock": {"$add": ["$stock", cantidad]},
            "updatedAt": ahora, "actualizadoLocal": textos.fecha_local(ahora), "actualizadoPor": cliente_de_la_peticion(),
            "ultimoCambio": {"$concat": [accion, ", existencia de ", {"$toString": "$stock"}, " a ",
                                         {"$toString": {"$add": ["$stock", cantidad]}}, " piezas"]},
        }}],
        return_document=ReturnDocument.BEFORE,
    )
    if not antes:
        actual = coleccion_productos(g.cluster).find_one({"_id": id_producto, "deleted": NO_BORRADO})
        if not actual:
            return producto_no_existe()
        return jsonify(error=f"No se puede: la existencia quedaría fuera de 0 a 99999 (hay {actual['stock']}).",
                       actual=producto_para_respuesta(actual)), 422
    registrar_operacion("ACTUALIZAR", id_producto, textos.operacion_ajuste_stock(antes, cantidad))
    return jsonify(producto_para_respuesta({**antes, "stock": antes["stock"] + cantidad, "updatedAt": ahora}))


@rutas_productos.delete("/<id_texto>")
def dar_de_baja(id_texto):
    """Borrado logico (deleted: true), para que la sincronizacion pueda propagarlo."""
    if not validaciones.es_id_mongo(id_texto):
        return producto_no_existe()
    version = validaciones.entero(request.args.get("version"), 1, 999999999)
    if version is None:
        return jsonify(error="Falta la versión del producto."), 400
    id_producto = ObjectId(id_texto)
    ahora = textos.ahora_utc()
    borrado = coleccion_productos(g.cluster).find_one_and_update(
        {"_id": id_producto, "version": version, "deleted": NO_BORRADO},
        {"$set": {"deleted": True, "updatedAt": ahora, "actualizadoLocal": textos.fecha_local(ahora),
                  "actualizadoPor": cliente_de_la_peticion(), "ultimoCambio": textos.ULTIMO_CAMBIO_BAJA},
         "$inc": {"version": 1}},
    )
    if not borrado:
        return responder_sin_coincidencia(id_producto)
    registrar_operacion("ELIMINAR", id_producto, textos.operacion_baja(borrado))
    return "", 204
