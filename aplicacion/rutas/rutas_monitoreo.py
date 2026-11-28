"""Consultas y monitoreo de la API (tambien responden bajo /api, por ejemplo /api/health).

    Consultas                         Monitoreo
    GET /estadisticas                 GET /health
    GET /sincronizacion               GET /clusters
    GET /sincronizacion/pendientes    GET /usuarios
    GET /sincronizacion/historial     GET /metrics
    GET /transformacion/ejemplo
    GET /movimientos
"""
import threading
import time

from flask import Blueprint, jsonify, request

from aplicacion.conexiones import conexion_neon
from aplicacion.consultas import consultas_dashboard
from aplicacion.clusters import enrutador_clusteres
from aplicacion.etl import sincronizacion_etl
from aplicacion.conexiones.conexion_mongo import CLUSTERES, clusteres_disponibles
from aplicacion.comun.configuracion import CRON_ETL, SEGUNDOS_TRASLAPE_ETL, SEGUNDOS_USUARIO_ACTIVO, ZONA_HORARIA
from aplicacion.consultas.estadisticas import PERIODOS_VALIDOS, calcular_estadisticas
from aplicacion.etl.programador_etl import proxima_corrida
from aplicacion.comun.textos_legibles import ahora_utc

rutas_monitoreo = Blueprint("monitoreo", __name__)
MOMENTO_DE_ARRANQUE = time.monotonic()
COLECCIONES_CONTADAS = ["ventas", "productos", "operaciones", "sucursales"]


class ResultadoGuardado:
    """Guarda un resultado unos segundos: varias pantallas consultando a la vez no repiten los conteos."""

    def __init__(self, segundos, calcular):
        self.segundos = segundos
        self.calcular = calcular
        self.valor = None
        self.momento = 0
        self.candado = threading.Lock()

    def obtener(self):
        with self.candado:
            if self.valor is None or time.monotonic() - self.momento >= self.segundos:
                self.valor = self.calcular()
                self.momento = time.monotonic()
            return self.valor


def _contar_documentos_en_mongo():
    por_cluster = []
    for cluster in clusteres_disponibles():
        fila = {"cluster": cluster.id}
        for nombre in COLECCIONES_CONTADAS:
            fila[nombre] = cluster.base[nombre].estimated_document_count()
        fila["total"] = sum(fila[nombre] for nombre in COLECCIONES_CONTADAS)
        por_cluster.append(fila)
    return {"total": sum(fila["total"] for fila in por_cluster), "clusters": por_cluster}


def _contar_filas_en_neon():
    sql = " UNION ALL ".join(f"SELECT '{tabla}' AS tabla, count(*)::int AS filas FROM {tabla}" for tabla in conexion_neon.TABLAS_SINCRONIZADAS)
    filas = conexion_neon.consultar(sql)
    return {"total": sum(fila["filas"] for fila in filas), "tablas": filas}


def _contar_en_una_base_de_neon(base):
    """Ventas y operaciones de una base de Neon, en total y por cluster. None si la base no responde."""
    if base.estado == "caida":
        return None
    sql = ("SELECT cluster_id AS cluster, 'ventas' AS tabla, count(*)::int AS filas FROM ventas GROUP BY cluster_id "
           "UNION ALL SELECT cluster_id, 'operaciones', count(*)::int FROM operaciones GROUP BY cluster_id")
    try:
        with base.conexiones.connection() as conexion:
            filas = conexion.execute(sql).fetchall()
    except Exception as error:
        if not conexion_neon.es_error_de_conexion(error):
            raise
        return None
    por_cluster = {cluster.id: {"cluster": cluster.id, "ventas": 0, "operaciones": 0} for cluster in CLUSTERES}
    for fila in filas:
        por_cluster.setdefault(fila["cluster"], {"cluster": fila["cluster"], "ventas": 0, "operaciones": 0})[fila["tabla"]] = fila["filas"]
    clusters = sorted(por_cluster.values(), key=lambda c: c["cluster"])
    return {"ventas": sum(c["ventas"] for c in clusters), "operaciones": sum(c["operaciones"] for c in clusters), "clusters": clusters}


def _contar_ventas_y_operaciones():
    """Cuantas ventas y operaciones hay en cada cluster de MongoDB y en cada base de Neon."""
    mongo = [{"cluster": c["cluster"], "ventas": c["ventas"], "operaciones": c["operaciones"]} for c in documentos_en_mongo.obtener()["clusters"]]
    return {
        "mongo": {"ventas": sum(c["ventas"] for c in mongo), "operaciones": sum(c["operaciones"] for c in mongo), "clusters": mongo},
        "neon": [{"base": base.id, "nombre": base.nombre, "estado": base.estado, "conteo": _contar_en_una_base_de_neon(base)}
                 for base in conexion_neon.BASES],
    }


documentos_en_mongo = ResultadoGuardado(2, _contar_documentos_en_mongo)
filas_en_neon = ResultadoGuardado(2, _contar_filas_en_neon)
ventas_y_operaciones = ResultadoGuardado(2, _contar_ventas_y_operaciones)
pendientes_por_copiar = ResultadoGuardado(1.5, sincronizacion_etl.contar_pendientes)
historial_reciente = ResultadoGuardado(1, sincronizacion_etl.estado_de_la_sincronizacion)


def estado_del_etl():
    """El historial puede venir guardado, pero "en ejecucion" se lee siempre en vivo."""
    datos = dict(historial_reciente.obtener())
    en_curso = sincronizacion_etl.ESTADO_DEL_ETL["enCurso"]
    if en_curso:
        datos["estado"] = "en_ejecucion"
    elif datos["ultimoResultado"] and datos["ultimoResultado"] != "OK":
        datos["estado"] = "error"
    else:
        datos["estado"] = "sincronizado"
    datos["enCurso"] = en_curso
    return datos


def segundos_encendida():
    return round(time.monotonic() - MOMENTO_DE_ARRANQUE)


# ---------- Consultas ----------
@rutas_monitoreo.get("/health")
def salud():
    try:
        conexion_neon.consultar("SELECT 1")
        postgresql = {"ok": True, **conexion_neon.estado_de_las_bases()}
    except Exception as error:
        postgresql = {"ok": False, "error": str(error), **conexion_neon.estado_de_las_bases()}
    mongodb = []
    for cluster in CLUSTERES:
        if not cluster.conectado:
            mongodb.append({"cluster": cluster.id, "nombre": cluster.nombre, "ok": False, "estado": cluster.estado, "error": cluster.error})
            continue
        inicio = time.monotonic()
        try:
            cluster.base.command("ping")
            mongodb.append({"cluster": cluster.id, "nombre": cluster.nombre, "ok": True, "estado": "conectado",
                            "latenciaMs": round((time.monotonic() - inicio) * 1000)})
        except Exception as error:
            mongodb.append({"cluster": cluster.id, "nombre": cluster.nombre, "ok": False, "estado": "error", "error": str(error)})
    todo_bien = postgresql["ok"] and any(c["ok"] for c in mongodb)
    # Degradado: falta algun cluster o se esta usando la base de respaldo.
    if not todo_bien:
        estado = "error"
    elif all(c["ok"] for c in mongodb) and not postgresql["enRespaldo"]:
        estado = "ok"
    else:
        estado = "degradado"
    return jsonify(
        estado=estado, hora=ahora_utc(), uptimeSegundos=segundos_encendida(), api={"ok": True}, postgresql=postgresql, mongodb=mongodb,
        scheduler={"cron": CRON_ETL, "zona": ZONA_HORARIA, "enEjecucion": sincronizacion_etl.ESTADO_DEL_ETL["enCurso"]},
    ), 200 if todo_bien else 503


@rutas_monitoreo.get("/estadisticas")
def estadisticas():
    dias = PERIODOS_VALIDOS.get(request.args.get("dias", "0"))
    if dias is None:
        return jsonify(error="Periodo inválido: usa dias=0, 1, 7 o 30."), 400
    return jsonify(calcular_estadisticas(dias))


@rutas_monitoreo.get("/sincronizacion")
def sincronizacion():
    return jsonify({
        **estado_del_etl(),
        "programacion": {"cron": CRON_ETL, "zona": ZONA_HORARIA, "proxima": proxima_corrida(), "traslapeSegundos": SEGUNDOS_TRASLAPE_ETL},
        "pendientes": pendientes_por_copiar.obtener(),
    })


@rutas_monitoreo.get("/sincronizacion/pendientes")
def pendientes_en_detalle():
    return jsonify(consultas_dashboard.pendientes_en_detalle())


@rutas_monitoreo.get("/sincronizacion/historial")
def historial_por_hora():
    return jsonify(consultas_dashboard.historial_por_hora(request.args.get("horas")))


@rutas_monitoreo.get("/transformacion/ejemplo")
def ejemplo_de_transformacion():
    ejemplo = consultas_dashboard.ejemplo_de_transformacion(request.args.get("n"))
    if not ejemplo:
        return jsonify(error="Todavía no hay ventas sincronizadas para mostrar."), 404
    return jsonify(ejemplo)


@rutas_monitoreo.get("/movimientos")
def movimientos():
    argumentos = request.args
    return jsonify(consultas_dashboard.movimientos(argumentos.get("cluster"), argumentos.get("tipo"), argumentos.get("q"), argumentos.get("pagina")))


# ---------- Monitoreo ----------
@rutas_monitoreo.get("/clusters")
def clusteres():
    documentos = documentos_en_mongo.obtener()
    pendientes = pendientes_por_copiar.obtener()
    resumen = []
    for cluster in enrutador_clusteres.resumen_de_clusteres():
        cluster["documentos"] = next((c["total"] for c in documentos["clusters"] if c["cluster"] == cluster["id"]), 0)
        cluster["pendientes"] = next((c["total"] for c in pendientes["clusters"] if c["cluster"] == cluster["id"]), 0)
        resumen.append(cluster)
    return jsonify(
        capacidadPorCluster=enrutador_clusteres.CAPACIDAD_POR_CLUSTER, capacidadTotal=enrutador_clusteres.CAPACIDAD_TOTAL,
        usuariosActivos=sum(len(c["usuarios"]) for c in resumen),
        clustersActivos=sum(1 for c in resumen if c["estado"] == "activo"),
        clustersConectados=sum(1 for c in resumen if c["estado"] in ("activo", "en_espera")),
        clusters=resumen,
    )


@rutas_monitoreo.get("/usuarios")
def usuarios():
    activos = enrutador_clusteres.usuarios_activos()
    return jsonify(activos=len(activos), capacidadTotal=enrutador_clusteres.CAPACIDAD_TOTAL,
                   inactivoTrasSegundos=SEGUNDOS_USUARIO_ACTIVO, usuarios=activos)


@rutas_monitoreo.get("/metrics")
def metricas():
    documentos = documentos_en_mongo.obtener()
    filas = filas_en_neon.obtener()
    pendientes = pendientes_por_copiar.obtener()
    etl = estado_del_etl()
    resumen = enrutador_clusteres.resumen_de_clusteres()
    return jsonify(
        mongodb={
            "documentosTotales": documentos["total"],
            "documentosSincronizados": max(0, documentos["total"] - pendientes["total"]),
            "documentosPendientes": pendientes["total"],
            "clustersActivos": sum(1 for c in resumen if c["estado"] == "activo"),
            "clustersConectados": sum(1 for c in resumen if c["estado"] in ("activo", "en_espera")),
            "clustersTotales": len(resumen),
            "usuariosConectados": sum(len(c["usuarios"]) for c in resumen),
            "porCluster": documentos["clusters"],
        },
        postgresql={
            "registrosTotales": filas["total"], "tablasSincronizadas": len(filas["tablas"]), "tablas": filas["tablas"],
            "erroresDeCarga": etl["erroresDeCarga"], "ultimaSincronizacion": etl["ultimaSincronizacion"],
            # Que base de Neon atiende: "principal" o "respaldo" (si la principal se cayo).
            **conexion_neon.estado_de_las_bases(),
        },
        sincronizacion={"estado": etl["estado"], "enEjecucion": etl["enCurso"], "proxima": proxima_corrida(), "cron": CRON_ETL},
        ventasYOperaciones=ventas_y_operaciones.obtener(),
        api={**enrutador_clusteres.TOTALES_DE_PETICIONES, "uptimeSegundos": segundos_encendida()},
    )
