"""Escalamiento dinamico: reparte a los usuarios activos entre los clusteres de MongoDB.

    Usuarios activos   Cluster utilizado
         1 - 20         Cluster Mongo #1
        21 - 40         Cluster Mongo #2
        41 - 60         Cluster Mongo #3
        61 - 80         Cluster Mongo #4
        81 - 100        Cluster Mongo #5

La API detecta sola a los clientes: cada uno se identifica con el encabezado
X-Cliente y cuenta como "usuario activo" mientras siga haciendo peticiones.
Al primer contacto se le asigna el primer cluster con lugar libre y todas sus
operaciones van ahi. Si deja de usar la API (o avisa que se va), su lugar queda libre.
"""
import threading
import time

from aplicacion.conexiones.conexion_mongo import CLUSTERES, cluster_por_id, clusteres_disponibles
from aplicacion.comun.configuracion import CAPACIDAD_POR_CLUSTER, SEGUNDOS_USUARIO_ACTIVO
from aplicacion.comun.textos_legibles import ahora_utc

CAPACIDAD_TOTAL = sum(CAPACIDAD_POR_CLUSTER)

_sesiones = {}  # cliente -> {"cliente", "cluster", "desde", "ultima", "peticiones"}
_candado = threading.Lock()
TOTALES_DE_PETICIONES = {"peticiones": 0, "lecturas": 0, "escrituras": 0}


def capacidad_de(id_cluster):
    return CAPACIDAD_POR_CLUSTER[id_cluster - 1]


def primer_usuario_de(id_cluster):
    """Primer usuario que atiende cada cluster: 1, 34 y 67."""
    return sum(CAPACIDAD_POR_CLUSTER[: id_cluster - 1]) + 1


def _quitar_inactivos():
    limite = time.monotonic() - SEGUNDOS_USUARIO_ACTIVO
    for cliente in [cliente for cliente, sesion in _sesiones.items() if sesion["ultima"] < limite]:
        del _sesiones[cliente]


def _usuarios_en(id_cluster):
    return [sesion for sesion in _sesiones.values() if sesion["cluster"] == id_cluster]


def _elegir_cluster(solo_anteriores_a=None):
    """Primer cluster disponible con lugar. Si todos estan llenos, el menos cargado."""
    candidatos = [c for c in clusteres_disponibles() if solo_anteriores_a is None or c.id < solo_anteriores_a]
    for cluster in candidatos:
        if len(_usuarios_en(cluster.id)) < capacidad_de(cluster.id):
            return cluster.id
    if solo_anteriores_a is not None or not candidatos:
        return None
    return min(candidatos, key=lambda c: len(_usuarios_en(c.id)) / capacidad_de(c.id)).id


def _asignar(cliente, puede_reubicarse):
    """Devuelve el cluster del cliente y lo registra como usuario activo.

    `puede_reubicarse`: el cliente empieza una tarea nueva, asi que puede pasar a
    un cluster anterior con lugar (se llenan primero los primeros).
    """
    _quitar_inactivos()
    sesion = _sesiones.get(cliente)
    if not sesion or not cluster_por_id(sesion["cluster"]).conectado:
        id_cluster = _elegir_cluster()
        if id_cluster is None:
            return None
        sesion = {"cliente": cliente, "cluster": id_cluster, "desde": ahora_utc(), "ultima": 0, "peticiones": sesion["peticiones"] if sesion else 0}
        _sesiones[cliente] = sesion
    elif puede_reubicarse:
        anterior = _elegir_cluster(solo_anteriores_a=sesion["cluster"])
        if anterior is not None:
            sesion["cluster"] = anterior
    sesion["ultima"] = time.monotonic()
    sesion["peticiones"] += 1
    return sesion["cluster"]


def cluster_para_peticion(cliente, es_segundo_plano, inicia_ciclo, es_lectura):
    """El cluster que atiende esta peticion, o None si no hay ninguno disponible.

    Las consultas en segundo plano (o sin X-Cliente) no cuentan como usuario activo.
    """
    with _candado:
        if not cliente or es_segundo_plano:
            _quitar_inactivos()
            sesion = _sesiones.get(cliente) if cliente else None
            if sesion and cluster_por_id(sesion["cluster"]).conectado:
                id_cluster = sesion["cluster"]
            else:
                disponibles = clusteres_disponibles()
                id_cluster = disponibles[0].id if disponibles else None
        else:
            id_cluster = _asignar(cliente, inicia_ciclo)
        if id_cluster is None:
            return None
        TOTALES_DE_PETICIONES["peticiones"] += 1
        TOTALES_DE_PETICIONES["lecturas" if es_lectura else "escrituras"] += 1
        cluster_por_id(id_cluster).peticiones += 1
        return id_cluster


def registrar_presencia(cliente, puede_reubicarse):
    """El cliente avisa "sigo aqui" sin pedir datos: conserva su lugar y sabe que cluster le toca.

    Sirve a los bots que esperan turno en la cola de su cluster: asi siguen contando
    como usuarios activos. No cuenta como peticion de datos. Devuelve None si no hay cluster.
    """
    with _candado:
        return _asignar(cliente, puede_reubicarse)


def liberar_lugar(cliente):
    with _candado:
        _sesiones.pop(cliente, None)


def usuarios_activos():
    with _candado:
        _quitar_inactivos()
        sesiones = sorted(_sesiones.values(), key=lambda s: (s["cluster"], s["desde"]))
        return [
            {"cliente": s["cliente"], "cluster": s["cluster"], "desde": s["desde"], "peticiones": s["peticiones"],
             "segundosSinActividad": round(time.monotonic() - s["ultima"], 1)}
            for s in sesiones
        ]


def resumen_de_clusteres():
    with _candado:
        _quitar_inactivos()
        resumen = []
        for cluster in CLUSTERES:
            usuarios = [s["cliente"] for s in sorted(_usuarios_en(cluster.id), key=lambda s: s["desde"])]
            # activo: atiende usuarios; en_espera: conectado y sin usuarios.
            estado = cluster.estado if not cluster.conectado else ("activo" if usuarios else "en_espera")
            desde = primer_usuario_de(cluster.id)
            resumen.append({
                "id": cluster.id, "nombre": cluster.nombre, "host": cluster.host, "usuarioMongo": cluster.usuario,
                "estado": estado, "error": cluster.error, "capacidad": capacidad_de(cluster.id),
                "rango": f"{desde} - {desde + capacidad_de(cluster.id) - 1}", "usuarios": usuarios, "peticiones": cluster.peticiones,
            })
        return resumen
