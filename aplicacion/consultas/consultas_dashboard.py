"""Consultas del dashboard (solo leen).

    GET /sincronizacion/pendientes  cada movimiento que falta por copiar, con el bot que lo hizo y su cluster
    GET /sincronizacion/historial   las corridas del ETL agrupadas por hora
    GET /transformacion/ejemplo     una venta real: su documento en MongoDB y las filas que genero en PostgreSQL
    GET /movimientos                que documento quedo en que cluster, de 20 en 20
"""
import re

from bson import ObjectId

from aplicacion.conexiones import conexion_neon
from aplicacion.comun import textos_legibles as textos
from aplicacion.conexiones.conexion_mongo import cluster_por_id, clusteres_disponibles, coleccion_operaciones, coleccion_productos, coleccion_ventas
from aplicacion.comun.configuracion import CANTIDAD_CLUSTERES, ZONA_HORARIA
from aplicacion.etl.sincronizacion_etl import FECHA_MINIMA, contar_pendientes, leer_marcas_de_agua
from aplicacion.comun.validaciones import es_id_mongo

LIMITE_POR_CLUSTER = 400  # documentos de cada tipo que se detallan por cluster
MOVIMIENTOS_POR_PAGINA = 20
OPERACION_SQL = {"CREAR": "INSERT", "ACTUALIZAR": "UPDATE", "ELIMINAR": "DELETE"}
VERBO = {"CREAR": "Alta de producto", "ACTUALIZAR": "Cambio de producto", "ELIMINAR": "Baja de producto"}


def a_entero(texto, por_omision, minimo, maximo):
    try:
        numero = int(texto)
    except (TypeError, ValueError):
        numero = por_omision
    return min(max(numero, minimo), maximo)


def texto_de_operacion(operacion, producto):
    if operacion.get("descripcion"):
        return operacion["descripcion"]
    nombre = producto["nombre"] if producto else "producto …" + str(operacion["productoId"])[-6:]
    codigo = f" ({producto['codigo']})" if producto and producto.get("codigo") else ""
    return f"{VERBO.get(operacion['tipo'], operacion['tipo'])}: {nombre}{codigo}"


def operacion_de_producto(producto):
    if producto.get("deleted") is True:
        return "DELETE"
    return "UPDATE" if producto["version"] > 1 or producto["updatedAt"] > producto["createdAt"] else "INSERT"


def nombres_de_productos(id_cluster, ids_texto):
    ids = [ObjectId(i) for i in {str(i) for i in ids_texto} if es_id_mongo(i)]
    if not ids:
        return {}
    documentos = coleccion_productos(id_cluster).find({"_id": {"$in": ids}}, {"nombre": 1, "codigo": 1})
    return {str(documento["_id"]): documento for documento in documentos}


# ---------- Pendientes, movimiento por movimiento ----------
def pendientes_de_un_cluster(cluster, desde):
    ventas = list(coleccion_ventas(cluster.id).find({"fecha": {"$gt": desde}}).sort("fecha", -1).limit(LIMITE_POR_CLUSTER))
    operaciones = list(coleccion_operaciones(cluster.id).find({"fecha": {"$gt": desde}}).sort("fecha", -1).limit(LIMITE_POR_CLUSTER))
    productos = list(coleccion_productos(cluster.id).find({"updatedAt": {"$gt": desde}}).sort("updatedAt", -1).limit(LIMITE_POR_CLUSTER))

    producto_por_id = {str(p["_id"]): p for p in productos}
    faltan = [o["productoId"] for o in operaciones if str(o["productoId"]) not in producto_por_id]
    producto_por_id.update(nombres_de_productos(cluster.id, faltan))

    # El ultimo movimiento pendiente que toco cada producto dice que bot lo cambio.
    ultimo_movimiento = {}

    def anotar(id_producto, movimiento):
        previo = ultimo_movimiento.get(str(id_producto))
        if not previo or movimiento["fecha"] > previo["fecha"]:
            ultimo_movimiento[str(id_producto)] = movimiento

    movimientos = []
    for venta in ventas:
        movimiento = {
            "documento": "venta", "operacion": "INSERT", "id": str(venta["_id"]), "cluster": cluster.id,
            "cliente": venta.get("cliente") or "anonimo", "fecha": venta["fecha"],
            "texto": f"Venta {textos.folio(venta['_id'])}: {textos.dinero_con_miles(venta['total'])} en "
                     f"{venta.get('sucursalNombre') or venta['sucursalId']}, caja {venta['caja']} "
                     f"({textos.articulos(textos.total_de_piezas(venta.get('items')))})",
        }
        movimientos.append(movimiento)
        for renglon in venta.get("items") or []:
            anotar(renglon["productoId"], movimiento)
    for operacion in operaciones:
        movimiento = {
            "documento": "operacion", "operacion": OPERACION_SQL.get(operacion["tipo"], operacion["tipo"]), "id": str(operacion["_id"]),
            "cluster": cluster.id, "cliente": operacion.get("cliente") or "anonimo", "fecha": operacion["fecha"],
            "texto": texto_de_operacion(operacion, producto_por_id.get(str(operacion["productoId"]))),
        }
        movimientos.append(movimiento)
        anotar(operacion["productoId"], movimiento)

    productos_pendientes = []
    for producto in productos:
        movimiento = ultimo_movimiento.get(str(producto["_id"]))
        if producto.get("ultimoCambio"):
            motivo = producto["ultimoCambio"]
        elif movimiento:
            motivo = (f"Stock descontado por la venta {textos.folio(movimiento['id'])}" if movimiento["documento"] == "venta"
                      else movimiento["texto"].split(":")[0])
        else:
            motivo = None
        codigo = f" ({producto['codigo']})" if producto.get("codigo") else ""
        productos_pendientes.append({
            "documento": "producto", "operacion": operacion_de_producto(producto), "id": str(producto["_id"]), "cluster": cluster.id,
            "cliente": movimiento["cliente"] if movimiento else producto.get("actualizadoPor"), "fecha": producto["updatedAt"],
            "texto": f"{producto['nombre']}{codigo}: {textos.dinero_con_miles(producto.get('precio'))}, stock {producto.get('stock')}, "
                     f"versión {producto['version']}{', dado de baja' if producto.get('deleted') is True else ''}",
            "motivo": motivo,
        })
    return movimientos, productos_pendientes


def pendientes_en_detalle():
    cuenta = contar_pendientes()
    marcas = leer_marcas_de_agua()
    movimientos, productos = [], []
    for cluster in clusteres_disponibles():
        de_este, productos_de_este = pendientes_de_un_cluster(cluster, marcas.get(cluster.id, FECHA_MINIMA))
        movimientos += de_este
        productos += productos_de_este
    movimientos.sort(key=lambda m: m["fecha"], reverse=True)
    productos.sort(key=lambda p: p["fecha"], reverse=True)
    return {"generado": textos.ahora_utc(), **cuenta, "movimientos": movimientos, "productosPendientes": productos,
            "detallados": len(movimientos) + len(productos), "limitePorCluster": LIMITE_POR_CLUSTER}


# ---------- Historial de corridas, agrupado por hora ----------
def historial_por_hora(horas_pedidas):
    horas = a_entero(horas_pedidas, 24, 1, 24 * 31)
    filas = conexion_neon.consultar(
        """SELECT id, inicio, fin, ventas, productos, operaciones, resultado, error, detalle, origen,
                  to_char(inicio AT TIME ZONE %s, 'YYYY-MM-DD') AS dia,
                  extract(hour FROM inicio AT TIME ZONE %s)::int AS hora
           FROM historial_sincronizacion
           WHERE inicio >= now() - make_interval(hours => %s::int)
           ORDER BY inicio DESC
           LIMIT 3000""",
        [ZONA_HORARIA, ZONA_HORARIA, horas],
    )
    grupos = []
    for fila in filas:
        grupo = grupos[-1] if grupos else None
        if not grupo or grupo["dia"] != fila["dia"] or grupo["hora"] != fila["hora"]:
            grupo = {"dia": fila["dia"], "hora": fila["hora"], "corridas": 0, "conDatos": 0, "errores": 0, "automaticas": 0,
                     "manuales": 0, "ventas": 0, "productos": 0, "operaciones": 0, "lista": []}
            grupos.append(grupo)
        grupo["corridas"] += 1
        grupo["conDatos"] += 1 if fila["ventas"] + fila["productos"] + fila["operaciones"] else 0
        grupo["errores"] += 1 if fila["resultado"] != "OK" else 0
        grupo["automaticas"] += 1 if fila["origen"] == "automatica" else 0
        grupo["manuales"] += 1 if fila["origen"] == "manual" else 0
        for campo in ("ventas", "productos", "operaciones"):
            grupo[campo] += fila[campo]
        por_cluster = [
            {"cluster": d.get("cluster"), "resultado": d.get("resultado"), "ventas": d.get("ventas") or 0, "productos": d.get("productos") or 0,
             "operaciones": d.get("operaciones") or 0, "error": d.get("error")}
            for d in (fila["detalle"] if isinstance(fila["detalle"], list) else [])
        ]
        grupo["lista"].append({
            "id": fila["id"], "inicio": fila["inicio"], "fin": fila["fin"],
            "duracionMs": round((fila["fin"] - fila["inicio"]).total_seconds() * 1000), "origen": fila["origen"],
            "ventas": fila["ventas"], "productos": fila["productos"], "operaciones": fila["operaciones"],
            "resultado": fila["resultado"], "error": fila["error"], "clusters": por_cluster,
        })
    return {"zona": ZONA_HORARIA, "horas": horas, "corridas": len(filas), "grupos": grupos}


# ---------- Un ejemplo real de la transformacion ----------
def ejemplo_de_transformacion(numero_pedido):
    """Una venta ya copiada (de preferencia con cliente y 2 articulos): su documento de MongoDB y sus filas en PostgreSQL."""
    salto = a_entero(numero_pedido, 0, 0, 5000)

    def buscar(condicion):
        return conexion_neon.consultar(f"SELECT v.id, v.cluster_id FROM ventas v {condicion} ORDER BY v.fecha DESC LIMIT 15 OFFSET %s", [salto])

    con_renglones = "WHERE v.cliente_id IS NOT NULL AND (SELECT count(*) FROM venta_detalle d WHERE d.venta_id = v.id) "
    candidatas = buscar(con_renglones + "= 2") or buscar(con_renglones + "BETWEEN 1 AND 4") or buscar("")

    for candidata in candidatas:
        cluster = cluster_por_id(candidata["cluster_id"])
        if not cluster.conectado or not es_id_mongo(candidata["id"]):
            continue
        documento = coleccion_ventas(cluster.id).find_one({"_id": ObjectId(candidata["id"])})
        ventas = conexion_neon.consultar(
            """SELECT id, cluster_id, sucursal_id, cliente_id, caja, cajero, total::float8 AS total, metodo_pago, fecha, sincronizado_en
               FROM ventas WHERE id = %s""", [candidata["id"]])
        if not documento or not ventas:
            continue
        detalle = conexion_neon.consultar(
            """SELECT venta_id, renglon, producto_id, codigo, nombre, precio::float8 AS precio, cantidad, importe::float8 AS importe
               FROM venta_detalle WHERE venta_id = %s ORDER BY renglon""", [candidata["id"]])
        venta = ventas[0]
        cliente = None
        if venta["cliente_id"]:
            clientes = conexion_neon.consultar("SELECT id, telefono, registrado_en FROM clientes WHERE id = %s", [venta["cliente_id"]])
            cliente = clientes[0] if clientes else None
        return {"n": salto, "cluster": cluster.id, "clusterNombre": cluster.nombre, "documento": documento,
                "tablas": {"clientes": cliente, "ventas": venta, "venta_detalle": detalle}}
    return None


# ---------- Movimientos: que documento quedo en que cluster ----------
def fila_de_venta(venta, cluster, marca):
    pago = "con tarjeta" if venta["metodoPago"] == "tarjeta" else "en efectivo"
    return {
        "coleccion": "ventas", "documento": "venta", "operacion": "INSERT", "id": str(venta["_id"]), "cluster": cluster.id,
        "cliente": venta.get("cliente") or "anonimo", "fecha": venta["fecha"],
        "texto": f"Venta {textos.folio(venta['_id'])} de {textos.dinero_con_miles(venta['total'])} en "
                 f"{venta.get('sucursalNombre') or venta['sucursalId']}, caja {venta['caja']}, cobrada {pago} "
                 f"({textos.articulos(textos.total_de_piezas(venta.get('items')))})",
        "detalle": "Se vendió: " + ", ".join(f"{r['cantidad']} × {r['nombre']} ({textos.dinero_con_miles(r['importe'])})" for r in venta.get("items") or []),
        "sincronizado": venta["fecha"] <= marca,
    }


def fila_de_producto(producto, cluster, marca):
    if producto.get("deleted") is True:
        estado = "dado de baja"
    else:
        estado = f"{textos.dinero_con_miles(producto.get('precio'))}, {textos.piezas(producto.get('stock'))} en existencia"
    codigo = f" ({producto['codigo']})" if producto.get("codigo") else ""
    return {
        "coleccion": "productos", "documento": "producto", "operacion": operacion_de_producto(producto), "id": str(producto["_id"]),
        "cluster": cluster.id, "cliente": producto.get("actualizadoPor"), "fecha": producto["updatedAt"],
        "texto": f"Producto {producto['nombre']}{codigo}: {estado}",
        "detalle": f"Último cambio: {producto.get('ultimoCambio') or 'sin registro'}. Versión {producto['version']}.",
        "sincronizado": producto["updatedAt"] <= marca,
    }


def movimientos(cluster_pedido, tipo, busqueda, pagina_pedida):
    """`busqueda` busca por _id exacto, por folio (ultimos 8 caracteres), por bot o por texto."""
    pagina = a_entero(pagina_pedida, 1, 1, 200)
    limite = pagina * MOVIMIENTOS_POR_PAGINA  # de cada coleccion basta traer hasta el final de esta pagina
    tipos = [tipo] if tipo in ("venta", "operacion", "producto") else ["venta", "operacion", "producto"]
    marcas = leer_marcas_de_agua()
    numero_de_cluster = a_entero(cluster_pedido, 0, 0, CANTIDAD_CLUSTERES)  # 0 = todos
    texto = str(busqueda or "").strip()[:60]
    es_id = re.fullmatch(r"[0-9a-fA-F]{24}", texto) is not None
    es_folio = re.fullmatch(r"[0-9a-fA-F]{8}", texto) is not None
    patron = {"$regex": re.escape(texto), "$options": "i"} if texto and not es_id else None

    def filtro(campos):
        if es_id:
            return {"_id": ObjectId(texto.lower())}
        if not patron:
            return {}
        condiciones = [{campo: patron} for campo in campos]
        if es_folio:
            condiciones.append({"$expr": {"$regexMatch": {"input": {"$toString": "$_id"}, "regex": texto + "$", "options": "i"}}})
        return {"$or": condiciones}

    filas, total = [], 0
    for cluster in clusteres_disponibles():
        if numero_de_cluster and cluster.id != numero_de_cluster:
            continue
        marca = marcas.get(cluster.id, FECHA_MINIMA)
        if "venta" in tipos:
            condicion = filtro(["cliente", "cajero", "sucursalNombre", "items.nombre", "telefonoCliente"])
            total += coleccion_ventas(cluster.id).count_documents(condicion)
            filas += [fila_de_venta(v, cluster, marca) for v in coleccion_ventas(cluster.id).find(condicion).sort("fecha", -1).limit(limite)]
        if "operacion" in tipos:
            condicion = filtro(["cliente", "tipo", "descripcion"])
            total += coleccion_operaciones(cluster.id).count_documents(condicion)
            operaciones = list(coleccion_operaciones(cluster.id).find(condicion).sort("fecha", -1).limit(limite))
            nombres = nombres_de_productos(cluster.id, [o["productoId"] for o in operaciones])
            filas += [{
                "coleccion": "operaciones", "documento": "operacion", "operacion": OPERACION_SQL.get(o["tipo"], o["tipo"]), "id": str(o["_id"]),
                "cluster": cluster.id, "cliente": o.get("cliente") or "anonimo", "fecha": o["fecha"],
                "texto": texto_de_operacion(o, nombres.get(str(o["productoId"]))), "sincronizado": o["fecha"] <= marca,
            } for o in operaciones]
        if "producto" in tipos:
            condicion = filtro(["nombre", "codigo", "actualizadoPor", "ultimoCambio"])
            total += coleccion_productos(cluster.id).count_documents(condicion)
            filas += [fila_de_producto(p, cluster, marca) for p in coleccion_productos(cluster.id).find(condicion).sort("updatedAt", -1).limit(limite)]

    # Se juntan los clusteres, se ordenan por fecha y se corta la pagina pedida.
    paginas = max(1, -(-total // MOVIMIENTOS_POR_PAGINA))
    pagina = min(pagina, paginas)  # si pidio una pagina que ya no existe, la ultima
    filas.sort(key=lambda f: f["fecha"], reverse=True)
    filas = filas[(pagina - 1) * MOVIMIENTOS_POR_PAGINA: pagina * MOVIMIENTOS_POR_PAGINA]
    totales = [{
        "cluster": c.id, "ventas": coleccion_ventas(c.id).estimated_document_count(),
        "operaciones": coleccion_operaciones(c.id).estimated_document_count(), "productos": coleccion_productos(c.id).estimated_document_count(),
    } for c in clusteres_disponibles()]
    return {
        "generado": textos.ahora_utc(), "filtro": {"cluster": numero_de_cluster, "tipo": tipos[0] if len(tipos) == 1 else "todo", "q": texto},
        "pagina": pagina, "paginas": paginas, "porPagina": MOVIMIENTOS_POR_PAGINA, "total": total, "totales": totales, "filas": filas,
    }
