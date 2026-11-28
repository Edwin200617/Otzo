"""Datos de la peticion en curso: quien la hace y que cluster de MongoDB la atiende."""
from flask import g, jsonify, request

from aplicacion.clusters.enrutador_clusteres import cluster_para_peticion


def cliente_de_la_peticion():
    """El encabezado X-Cliente (por ejemplo bot-3), o "anonimo"."""
    return (request.headers.get("X-Cliente") or "")[:100] or "anonimo"


def asignar_cluster():
    """Se ejecuta antes de cada ruta del catalogo: deja en g.cluster el cluster del cliente."""
    cliente = (request.headers.get("X-Cliente") or "")[:100]
    id_cluster = cluster_para_peticion(
        cliente,
        es_segundo_plano=request.headers.get("X-Segundo-Plano") == "1",
        inicia_ciclo=request.headers.get("X-Inicio-Ciclo") == "1",
        es_lectura=request.method == "GET",
    )
    if id_cluster is None:
        return jsonify(error="No hay ningún clúster de MongoDB disponible."), 503
    g.cluster = id_cluster
    return None


def anotar_cluster_en_respuesta(respuesta):
    """La API le dice al cliente que cluster lo atendio (encabezado X-Cluster)."""
    if "cluster" in g:
        respuesta.headers["X-Cluster"] = str(g.cluster)
    return respuesta


def cuerpo_json():
    """El cuerpo de la peticion como diccionario ({} si no trae nada)."""
    datos = request.get_json(silent=True)
    return datos if isinstance(datos, dict) else {}
