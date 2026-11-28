"""Sincronizacion ETL: MongoDB Atlas (5 clusteres) -> PostgreSQL (Neon).

Por cada cluster de MongoDB:
1. Extraer: lee solo lo que cambio desde la ultima sincronizacion de ese
   cluster (su "marca de agua"), mas un traslape de 2 minutos hacia atras.
2. Transformar: una venta (un documento con sus articulos y el telefono del
   cliente) se separa en 1 fila de ventas, N de venta_detalle y, si trae
   telefono, 1 de clientes.
3. Cargar: dentro de una transaccion por cluster. Si algo falla se deshace todo
   lo de ese cluster y su marca no avanza.

Integridad:
- Sin duplicados: cada fila usa el _id de MongoDB como llave primaria y la carga
  ignora lo que ya existe (ON CONFLICT). Releer no duplica.
- Sin perdidas: una venta toma su fecha antes de terminar de guardarse; el
  traslape hace que la siguiente corrida vuelva a mirar ese lapso.
- Llaves foraneas: los productos se leen sin limite superior y, si una venta
  menciona un producto que no vino en el lote, se trae aparte.

Copia espejo: cada corrida carga lo mismo en la base principal y en la de
respaldo. Cada base guarda su propia marca de agua por cluster, asi que si una
estuvo caida, la siguiente corrida le copia todo lo que le falta. Cuando la
principal vuelve no se espera a la siguiente corrida: se pone al dia en ese
momento (poner_al_dia_la_principal) y despues vuelve a atender las consultas.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from psycopg.types.json import Jsonb

from aplicacion.conexiones import conexion_neon
from aplicacion.conexiones.conexion_mongo import CLUSTERES, clusteres_disponibles, coleccion_operaciones, coleccion_productos, coleccion_ventas
from aplicacion.comun.configuracion import SEGUNDOS_TRASLAPE_ETL
from aplicacion.comun.datos_fijos import SUCURSALES
from aplicacion.comun.textos_legibles import ahora_utc
from aplicacion.comun.validaciones import es_id_mongo

FILAS_POR_LOTE = 500
FECHA_MINIMA = datetime(1970, 1, 1, tzinfo=timezone.utc)

# Estado en memoria, para el indicador "Sincronizado / En ejecucion / Error".
ESTADO_DEL_ETL = {"enCurso": False, "corridas": 0}
_candado_del_etl = threading.Lock()


def insertar_por_lotes(conexion, filas, sql_con_valores):
    """Inserta filas por lotes y devuelve cuantas se escribieron de verdad (las repetidas no cuentan).

    `sql_con_valores` recibe el texto "(%s, %s), (%s, %s)..." de cada lote.
    """
    escritas = 0
    for inicio in range(0, len(filas), FILAS_POR_LOTE):
        lote = filas[inicio:inicio + FILAS_POR_LOTE]
        marcadores = ", ".join("(" + ", ".join(["%s"] * len(fila)) + ")" for fila in lote)
        cursor = conexion.execute(sql_con_valores(marcadores), [valor for fila in lote for valor in fila])
        escritas += cursor.rowcount
    return escritas


def leer_marcas_de_agua(conexion=None):
    """Hasta que momento ya se copio cada cluster: {id_cluster: fecha}."""
    sql = "SELECT id, ultima_sincronizacion FROM estado_sincronizacion"
    filas = conexion.execute(sql).fetchall() if conexion else conexion_neon.consultar(sql)
    return {fila["id"]: fila["ultima_sincronizacion"] for fila in filas}


def sincronizar_cluster(cluster, inicio, base):
    """Copia un cluster a una base de Neon, en una sola transaccion."""
    with base.conexiones.connection() as conexion, conexion.transaction():
        marca = leer_marcas_de_agua(conexion).get(cluster.id, FECHA_MINIMA)
        desde = max(FECHA_MINIMA, marca - timedelta(seconds=SEGUNDOS_TRASLAPE_ETL))

        # ---------- 1. Extraer ----------
        rango = {"$gt": desde, "$lte": inicio}
        ventas = list(coleccion_ventas(cluster.id).find({"fecha": rango}))
        operaciones = list(coleccion_operaciones(cluster.id).find({"fecha": rango}))
        # Los productos van al final y sin limite superior: asi el lote trae la
        # version mas reciente de todo producto que aparezca en las ventas leidas.
        productos = list(coleccion_productos(cluster.id).find({"updatedAt": {"$gt": desde}}))

        # Productos mencionados que no vinieron en el lote ni estan ya en PostgreSQL.
        en_el_lote = {str(producto["_id"]) for producto in productos}
        mencionados = {renglon["productoId"] for venta in ventas for renglon in venta["items"]}
        mencionados |= {operacion["productoId"] for operacion in operaciones}
        fuera_del_lote = list(mencionados - en_el_lote)
        if fuera_del_lote:
            ya_estan = {fila["id"] for fila in conexion.execute("SELECT id FROM productos WHERE id = ANY(%s)", [fuera_del_lote]).fetchall()}
            faltan = [ObjectId(i) for i in fuera_del_lote if i not in ya_estan and es_id_mongo(i)]
            if faltan:
                productos += list(coleccion_productos(cluster.id).find({"_id": {"$in": faltan}}))

        # ---------- 2 y 3. Transformar y cargar ----------
        # Productos: nuevos, o con una version mas nueva, o con la misma version y un
        # cambio mas reciente (el stock cambia sin subir la version).
        productos_copiados = insertar_por_lotes(
            conexion,
            [(str(p["_id"]), cluster.id, p.get("codigo") or "", p["nombre"], p.get("precio") or 0, p.get("stock") or 0,
              p["version"], p.get("deleted") is True, p["createdAt"], p["updatedAt"]) for p in productos],
            lambda valores: f"""
                INSERT INTO productos (id, cluster_id, codigo, nombre, precio, stock, version, eliminado, creado_en, actualizado_en)
                VALUES {valores}
                ON CONFLICT (id) DO UPDATE SET
                  codigo = EXCLUDED.codigo, nombre = EXCLUDED.nombre, precio = EXCLUDED.precio,
                  stock = EXCLUDED.stock, version = EXCLUDED.version, eliminado = EXCLUDED.eliminado,
                  actualizado_en = EXCLUDED.actualizado_en, sincronizado_en = now()
                WHERE productos.version < EXCLUDED.version
                   OR (productos.version = EXCLUDED.version AND productos.actualizado_en < EXCLUDED.actualizado_en)""",
        )

        # Clientes: el telefono que venia dentro de la venta pasa a su propia tabla.
        telefonos = sorted({venta["telefonoCliente"] for venta in ventas if venta.get("telefonoCliente")})
        id_de_cliente = {}
        if telefonos:
            insertar_por_lotes(conexion, [(telefono,) for telefono in telefonos],
                               lambda valores: f"INSERT INTO clientes (telefono) VALUES {valores} ON CONFLICT (telefono) DO NOTHING")
            filas = conexion.execute("SELECT id, telefono FROM clientes WHERE telefono = ANY(%s)", [telefonos]).fetchall()
            id_de_cliente = {fila["telefono"]: fila["id"] for fila in filas}

        # Ventas: una fila por venta...
        ventas_copiadas = insertar_por_lotes(
            conexion,
            [(str(v["_id"]), cluster.id, v["sucursalId"], id_de_cliente.get(v.get("telefonoCliente")), v["caja"], v["cajero"],
              v["total"], v["metodoPago"], v["fecha"]) for v in ventas],
            lambda valores: f"""
                INSERT INTO ventas (id, cluster_id, sucursal_id, cliente_id, caja, cajero, total, metodo_pago, fecha)
                VALUES {valores} ON CONFLICT (id) DO NOTHING""",
        )
        # ...y una fila por cada articulo vendido.
        insertar_por_lotes(
            conexion,
            [(str(v["_id"]), numero, r["productoId"], r["codigo"], r["nombre"], r["precio"], r["cantidad"], r["importe"])
             for v in ventas for numero, r in enumerate(v["items"], start=1)],
            lambda valores: f"""
                INSERT INTO venta_detalle (venta_id, renglon, producto_id, codigo, nombre, precio, cantidad, importe)
                VALUES {valores} ON CONFLICT (venta_id, renglon) DO NOTHING""",
        )

        operaciones_copiadas = insertar_por_lotes(
            conexion,
            [(str(o["_id"]), cluster.id, o["tipo"], o["productoId"], o["cliente"], o["fecha"], o.get("descripcion")) for o in operaciones],
            lambda valores: f"""
                INSERT INTO operaciones (id, cluster_id, tipo, producto_id, cliente, fecha, descripcion)
                VALUES {valores} ON CONFLICT (id) DO NOTHING""",
        )

        conexion.execute(
            "INSERT INTO estado_sincronizacion (id, ultima_sincronizacion) VALUES (%s, %s) "
            "ON CONFLICT (id) DO UPDATE SET ultima_sincronizacion = EXCLUDED.ultima_sincronizacion",
            [cluster.id, inicio],
        )
    return {"cluster": cluster.id, "resultado": "OK", "ventas": ventas_copiadas, "productos": productos_copiados,
            "operaciones": operaciones_copiadas, "leidos": len(ventas) + len(productos) + len(operaciones)}


def sincronizar_base(base, inicio, origen):
    """Una corrida completa sobre una base: sucursales, cada cluster y su renglon en el historial."""
    detalle, errores = [], []
    try:
        if not conexion_neon.base_lista_para_cargar(base):
            raise RuntimeError(f"la base {base.nombre.lower()} no responde: {base.error or 'sin conexión'}")
        with base.conexiones.connection() as conexion:
            insertar_por_lotes(conexion, [(s["id"], s["nombre"]) for s in SUCURSALES],
                               lambda valores: f"INSERT INTO sucursales (id, nombre) VALUES {valores} ON CONFLICT (id) DO UPDATE SET nombre = EXCLUDED.nombre")
        for cluster in CLUSTERES:
            if cluster.estado == "sin_configurar":
                continue
            try:
                if not cluster.conectado:
                    raise RuntimeError(cluster.error or "sin conexión")
                detalle.append(sincronizar_cluster(cluster, inicio, base))
            except Exception as error:
                mensaje = str(error).strip()[:300]
                errores.append(f"{cluster.nombre}: {mensaje}")
                detalle.append({"cluster": cluster.id, "resultado": "ERROR", "error": mensaje, "ventas": 0, "productos": 0, "operaciones": 0})
    except Exception as error:
        errores.append(str(error).strip()[:300])

    resumen = {campo: sum(d.get(campo, 0) for d in detalle) for campo in ("ventas", "productos", "operaciones")}
    resultado = "ERROR" if errores else "OK"
    motivo = " | ".join(errores) or None
    if base.estado != "caida":
        try:
            with base.conexiones.connection() as conexion:
                conexion.execute(
                    "INSERT INTO historial_sincronizacion (inicio, fin, ventas, productos, operaciones, resultado, error, detalle, origen) "
                    "VALUES (%s, now(), %s, %s, %s, %s, %s, %s, %s)",
                    [inicio, resumen["ventas"], resumen["productos"], resumen["operaciones"], resultado, motivo, Jsonb(detalle), origen],
                )
        except Exception as error:
            print(f"[ETL] No se pudo guardar el historial en la base {base.nombre.lower()}: {error}")
    return {"base": base.id, "resultado": resultado, "motivo": motivo, **resumen, "clusters": detalle}


def sincronizar(origen="manual"):
    """Una corrida del ETL. `origen`: "automatica" (el programador), "manual" (el boton) o "recuperacion" (la principal volvio).

    Carga en la principal y en el respaldo a la vez. Se informa el resultado de la
    base activa; el de cada base va en "bases".
    """
    with _candado_del_etl:
        if ESTADO_DEL_ETL["enCurso"]:
            return {"resultado": "OMITIDA", "motivo": "Ya hay una sincronización en curso."}
        ESTADO_DEL_ETL["enCurso"] = True
    inicio = ahora_utc()
    try:
        with ThreadPoolExecutor(len(conexion_neon.BASES)) as hilos:
            por_base = list(hilos.map(lambda base: sincronizar_base(base, inicio, origen), conexion_neon.BASES))
    finally:
        ESTADO_DEL_ETL["enCurso"] = False
        ESTADO_DEL_ETL["corridas"] += 1
    principal = next((r for r in por_base if r["base"] == "principal"), None)
    if principal and principal["resultado"] == "OK":
        conexion_neon.principal_al_dia()
    activa = conexion_neon.base_activa().id
    de_la_activa = next((r for r in por_base if r["base"] == activa), por_base[0])
    otras_con_error = [f"base {r['base']}: {r['motivo']}" for r in por_base if r is not de_la_activa and r["resultado"] != "OK"]
    motivos = [m for m in [de_la_activa["motivo"], *otras_con_error] if m]
    return {
        "resultado": de_la_activa["resultado"], "motivo": " | ".join(motivos) or None, "hasta": inicio,
        "ventas": de_la_activa["ventas"], "productos": de_la_activa["productos"], "operaciones": de_la_activa["operaciones"],
        "clusters": de_la_activa["clusters"],
        "bases": [{clave: r[clave] for clave in ("base", "resultado", "motivo", "ventas", "productos", "operaciones")} for r in por_base],
    }


def contar_pendientes():
    """Cuanto hay en MongoDB que aun no se copia a PostgreSQL, por cluster."""
    marcas = leer_marcas_de_agua()
    por_cluster = []
    for cluster in clusteres_disponibles():
        desde = marcas.get(cluster.id, FECHA_MINIMA)
        ventas = coleccion_ventas(cluster.id).count_documents({"fecha": {"$gt": desde}})
        productos = coleccion_productos(cluster.id).count_documents({"updatedAt": {"$gt": desde}})
        operaciones = coleccion_operaciones(cluster.id).count_documents({"fecha": {"$gt": desde}})
        por_cluster.append({"cluster": cluster.id, "desde": marcas.get(cluster.id), "ventas": ventas, "productos": productos,
                            "operaciones": operaciones, "total": ventas + productos + operaciones})
    fechas = [x["desde"] for x in por_cluster if x["desde"]]
    totales = {campo: sum(x[campo] for x in por_cluster) for campo in ("ventas", "productos", "operaciones", "total")}
    return {"desde": min(fechas) if fechas else None, **totales, "clusters": por_cluster}


def estado_de_la_sincronizacion():
    marcas = leer_marcas_de_agua()
    historial = conexion_neon.consultar(
        "SELECT inicio, fin, ventas, productos, operaciones, resultado, error, detalle FROM historial_sincronizacion ORDER BY id DESC LIMIT 8")
    errores_de_carga = conexion_neon.consultar("SELECT count(*)::int AS n FROM historial_sincronizacion WHERE resultado <> 'OK'")[0]["n"]
    ultima = historial[0] if historial else None
    return {
        "enCurso": ESTADO_DEL_ETL["enCurso"],
        "ultimaSincronizacion": max(marcas.values()) if marcas else None,
        "ultimoResultado": ultima["resultado"] if ultima else None,
        "ultimoError": ultima["error"] if ultima else None,
        "erroresDeCarga": errores_de_carga,
        "marcas": [{"cluster": cluster, "ultimaSincronizacion": fecha} for cluster, fecha in sorted(marcas.items())],
        "historial": historial,
    }


def poner_al_dia_la_principal():
    """La principal volvio: corre el ETL en ese momento para copiarle lo que le falta.

    Si ya hay una corrida en curso se espera a que termine; si falla, se reintenta.
    """
    while conexion_neon.BASE_PRINCIPAL.estado == "poniendose_al_dia":
        sincronizar("recuperacion")
        if conexion_neon.BASE_PRINCIPAL.estado == "poniendose_al_dia":
            time.sleep(5)


conexion_neon.al_volver_la_principal = poner_al_dia_la_principal
