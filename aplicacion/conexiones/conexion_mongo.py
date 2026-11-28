"""Conexion a MongoDB Atlas: cinco clusteres independientes.

Cada cluster guarda las mismas colecciones (ventas, productos, operaciones y
sucursales) y atiende a un grupo de usuarios: el enrutador decide a cual va
cada cliente segun cuantos usuarios hay activos. El ETL lee de los cinco.
"""
import threading
from concurrent.futures import ThreadPoolExecutor

from pymongo import MongoClient

from aplicacion.comun.configuracion import DATOS_CLUSTERES, NOMBRE_BASE_MONGO
from aplicacion.comun.datos_fijos import CATALOGO_BASE, SUCURSALES
from aplicacion.comun.textos_legibles import ahora_utc

SEGUNDOS_ENTRE_REINTENTOS = 30


class ClusterNoDisponible(Exception):
    """La peticion necesita un cluster que no esta conectado (la API responde 503)."""


class ClusterMongo:
    def __init__(self, datos):
        self.id = datos["id"]
        self.nombre = datos["nombre"]
        self.host = datos["host"]
        self.usuario = datos["usuario"]
        self.uri = datos["uri"]
        self.estado = "desconectado" if self.uri else "sin_configurar"
        self.error = None if self.uri else f"Falta su conexión en .env (MONGODB_CONTRASENA y MONGODB_HOST_{self.id})."
        self.cliente = None
        self.base = None
        self.peticiones = 0
        self.candado = threading.Lock()

    @property
    def conectado(self):
        return self.estado == "conectado"


CLUSTERES = [ClusterMongo(datos) for datos in DATOS_CLUSTERES]


def explicar_error(error):
    """Convierte el error del controlador en una explicacion que se pueda seguir."""
    mensaje = str(error)
    if "bad auth" in mensaje or "Authentication failed" in mensaje:
        return "Usuario o contraseña incorrectos: revisa MONGODB_CONTRASENA y que ese usuario tenga la misma contraseña en este proyecto de Atlas."
    if any(texto in mensaje for texto in ("NXDOMAIN", "DNS", "querySrv", "nodename nor servname")):
        return "No se encontró el clúster: revisa su dirección (MONGODB_HOST) en .env."
    if any(texto in mensaje for texto in ("timed out", "Timeout", "SSL", "connection closed", "ECONNRESET")):
        return "Atlas no aceptó la conexión: agrega tu IP actual en Network Access de este proyecto."
    return mensaje[:200]


def cargar_datos_base(base):
    """Sucursales y, si el cluster esta vacio, el catalogo base para que sus usuarios puedan vender.

    Los indices ya existen en los cinco clusteres: fecha (ventas y operaciones),
    updatedAt y codigo unico (productos).
    """
    for sucursal in SUCURSALES:
        base.sucursales.update_one({"_id": sucursal["id"]}, {"$set": {"nombre": sucursal["nombre"]}}, upsert=True)
    if base.productos.estimated_document_count() == 0:
        ahora = ahora_utc()
        base.productos.insert_many([
            {"codigo": codigo, "nombre": nombre, "precio": precio, "stock": stock, "version": 1, "deleted": False, "createdAt": ahora, "updatedAt": ahora}
            for codigo, nombre, precio, stock in CATALOGO_BASE
        ])


def conectar_cluster(cluster):
    with cluster.candado:
        if not cluster.uri or cluster.conectado:
            return
        cluster.estado = "conectando"
        cliente = None
        try:
            cliente = MongoClient(cluster.uri, serverSelectionTimeoutMS=10000, tz_aware=True)
            base = cliente[NOMBRE_BASE_MONGO]
            base.command("ping")
            cargar_datos_base(base)
            cluster.cliente, cluster.base = cliente, base
            cluster.estado, cluster.error = "conectado", None
            print(f'{cluster.nombre}: conectado ({cluster.host}) como "{cluster.usuario}".')
        except Exception as error:
            cluster.estado, cluster.error = "error", explicar_error(error)
            if cliente:
                cliente.close()
            print(f"{cluster.nombre}: sin conexión. {cluster.error}")


def _reintentar_clusteres_caidos():
    for cluster in CLUSTERES:
        if cluster.estado == "error":
            conectar_cluster(cluster)
    _programar_reintento()


def _programar_reintento():
    temporizador = threading.Timer(SEGUNDOS_ENTRE_REINTENTOS, _reintentar_clusteres_caidos)
    temporizador.daemon = True
    temporizador.start()


def conectar_mongo():
    """Conecta los cinco clusteres a la vez. Los que fallen se reintentan cada 30 segundos."""
    with ThreadPoolExecutor(len(CLUSTERES)) as hilos:
        list(hilos.map(conectar_cluster, CLUSTERES))
    if not clusteres_disponibles():
        errores = [cluster.error for cluster in CLUSTERES if cluster.error]
        raise SystemExit(f"Ningún clúster de MongoDB aceptó la conexión. {errores[0] if errores else ''}")
    _programar_reintento()


def cerrar_mongo():
    for cluster in CLUSTERES:
        if cluster.cliente:
            cluster.cliente.close()
        cluster.cliente = cluster.base = None
        if cluster.conectado:
            cluster.estado = "desconectado"


def clusteres_disponibles():
    return [cluster for cluster in CLUSTERES if cluster.conectado]


def cluster_por_id(id_cluster):
    return CLUSTERES[id_cluster - 1]


def coleccion(id_cluster, nombre):
    cluster = cluster_por_id(id_cluster)
    if not cluster.conectado:
        raise ClusterNoDisponible(f"El clúster {id_cluster} no está disponible.")
    return cluster.base[nombre]


def coleccion_ventas(id_cluster):
    return coleccion(id_cluster, "ventas")


def coleccion_productos(id_cluster):
    return coleccion(id_cluster, "productos")


def coleccion_operaciones(id_cluster):
    """Bitacora de altas, cambios y bajas del catalogo."""
    return coleccion(id_cluster, "operaciones")
