"""API REST de Otzo: arma la aplicacion Flask con todas sus rutas.

    Clientes (bots)  ->  API REST  ->  5 clusteres de MongoDB Atlas
                                            |  ETL cada 3 minutos
                                            v
                                  PostgreSQL en Neon (principal + respaldo)
"""
import os
import time
from datetime import datetime, timezone
from decimal import Decimal

from bson import ObjectId
from flask import Flask, g, jsonify, request
from flask.json.provider import DefaultJSONProvider

from caida import caida_neon
from aplicacion.clusters.peticion_actual import cuerpo_json
from aplicacion.conexiones.conexion_mongo import ClusterNoDisponible
from aplicacion.comun.datos_fijos import CAJAS_POR_SUCURSAL, SUCURSALES
from aplicacion.clusters.enrutador_clusteres import liberar_lugar, registrar_presencia
from aplicacion.rutas.rutas_monitoreo import rutas_monitoreo
from aplicacion.rutas.rutas_productos import rutas_productos
from aplicacion.rutas.rutas_ventas import rutas_ventas
from aplicacion.etl.sincronizacion_etl import sincronizar
from aplicacion.comun.textos_legibles import ZONA_LOCAL


class FormatoJson(DefaultJSONProvider):
    """Fechas en ISO 8601 (UTC, con milisegundos), ids de MongoDB como texto y numeros de PostgreSQL como float."""

    ensure_ascii = False
    sort_keys = False

    @staticmethod
    def default(valor):
        if isinstance(valor, datetime):
            if valor.tzinfo is None:
                valor = valor.replace(tzinfo=timezone.utc)
            return valor.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        if isinstance(valor, ObjectId):
            return str(valor)
        if isinstance(valor, Decimal):
            return float(valor)
        return DefaultJSONProvider.default(valor)


def anotar_peticion_en_consola(respuesta):
    """Una linea por peticion en la ventana de la API: hora, cliente, metodo, ruta, respuesta, cluster y tiempo.

    No se muestran las consultas automaticas del panel (cada segundo, sin X-Cliente).
    """
    cliente = request.headers.get("X-Cliente") or ""
    es_navegador = "Mozilla" in (request.headers.get("User-Agent") or "")
    automatica = not cliente and request.method == "GET" and (request.headers.get("X-Segundo-Plano") == "1" or not es_navegador)
    if not automatica:
        milisegundos = (time.monotonic() - g.inicio_de_peticion) * 1000
        hora = datetime.now(ZONA_LOCAL).strftime("%H:%M:%S")
        quien = cliente or ("navegador" if es_navegador else "sistema")
        cluster = f"cluster {respuesta.headers['X-Cluster']}" if "X-Cluster" in respuesta.headers else ""
        print(f"{hora}  {quien:<9}  {request.method:<6}  {request.full_path.rstrip('?')[:40]:<40}  {respuesta.status_code}  {cluster:<9}  {milisegundos:5.0f} ms", flush=True)
    return respuesta


def crear_aplicacion():
    aplicacion = Flask(__name__)
    aplicacion.json = FormatoJson(aplicacion)
    aplicacion.url_map.strict_slashes = False

    aplicacion.before_request(lambda: setattr(g, "inicio_de_peticion", time.monotonic()))
    aplicacion.after_request(anotar_peticion_en_consola)

    @aplicacion.get("/")
    def descripcion_de_la_api():
        """La raiz describe la API. Aqui no hay paginas web: los clientes son los bots."""
        return jsonify(
            nombre="API REST de Otzo",
            catalogos=["GET /api/productos", "POST /api/productos", "PUT /api/productos/<id>", "PATCH /api/productos/<id>/stock",
                       "DELETE /api/productos/<id>", "GET /api/ventas", "POST /api/ventas", "GET /api/sucursales"],
            consultas=["GET /estadisticas", "GET /sincronizacion", "GET /sincronizacion/pendientes", "GET /sincronizacion/historial",
                       "GET /transformacion/ejemplo", "GET /movimientos"],
            monitoreo=["GET /health", "GET /clusters", "GET /usuarios", "GET /metrics"],
            sesion=["POST /api/sesion/presente", "POST /api/sesion/salir"],
            sincronizar="POST /api/sync",
        )

    @aplicacion.get("/api/sucursales")
    def sucursales():
        return jsonify(sucursales=SUCURSALES, cajas=CAJAS_POR_SUCURSAL)

    @aplicacion.post("/api/sesion/presente")
    def presente():
        """Un cliente avisa que sigue activo (sin pedir datos) y recibe su cluster.

        Con X-Inicio-Ciclo: 1 puede pasar a un cluster anterior con lugar.
        """
        cliente = (request.headers.get("X-Cliente") or "")[:100]
        if not cliente:
            return jsonify(error="Falta el encabezado X-Cliente."), 400
        id_cluster = registrar_presencia(cliente, puede_reubicarse=request.headers.get("X-Inicio-Ciclo") == "1")
        if id_cluster is None:
            return jsonify(error="No hay ningún clúster de MongoDB disponible."), 503
        respuesta = jsonify(cluster=id_cluster)
        respuesta.headers["X-Cluster"] = str(id_cluster)
        return respuesta

    @aplicacion.post("/api/sesion/salir")
    def salir():
        """Un cliente avisa que termino: libera su lugar en el cluster sin esperar a que caduque."""
        liberar_lugar((request.headers.get("X-Cliente") or "")[:100])
        return "", 204

    @aplicacion.route("/api/simulacion/caida-principal", methods=["GET", "POST"])
    def caida_de_la_principal():
        """Apaga o enciende de verdad la base principal de Neon (ver caida/caida_neon.py).

        Solo funciona con SIMULACION_CAIDA=si en el .env y solo desde esta PC o la VM.
        POST {"apagar": true} apaga; {"apagar": false} enciende; GET dice como esta.
        """
        if os.getenv("SIMULACION_CAIDA") != "si":
            return jsonify(error="La simulación de caída está desactivada. Pon SIMULACION_CAIDA=si en el .env de la API."), 403
        if request.remote_addr not in ("127.0.0.1", "::1", "10.0.2.2"):
            return jsonify(error="La simulación solo se puede usar desde esta PC o desde la máquina virtual."), 403
        try:
            if request.method == "GET":
                return jsonify(caida_neon.estado_principal())
            apagar = cuerpo_json().get("apagar")
            if apagar not in (True, False):
                return jsonify(error="Falta el campo apagar (true o false)."), 400
            mensaje = caida_neon.apagar_principal() if apagar else caida_neon.encender_principal()
            return jsonify(mensaje=mensaje)
        except caida_neon.ErrorDeNeon as error:
            return jsonify(error=str(error)), 502

    @aplicacion.post("/api/sync")
    def sincronizar_ahora():
        """Inicio manual del ETL (ademas del automatico, cada 3 minutos)."""
        return jsonify(sincronizar("manual"))

    # Catalogos: el enrutador manda las operaciones de cada cliente a su cluster.
    aplicacion.register_blueprint(rutas_productos)
    aplicacion.register_blueprint(rutas_ventas)
    # Consultas y monitoreo, en / y tambien en /api.
    aplicacion.register_blueprint(rutas_monitoreo)
    aplicacion.register_blueprint(rutas_monitoreo, url_prefix="/api", name="monitoreo_en_api")

    @aplicacion.errorhandler(404)
    def ruta_no_encontrada(_error):
        return jsonify(error="Ruta no encontrada."), 404

    @aplicacion.errorhandler(405)
    def metodo_no_permitido(_error):
        return jsonify(error="Método no permitido en esta ruta."), 405

    @aplicacion.errorhandler(ClusterNoDisponible)
    def cluster_no_disponible(error):
        return jsonify(error=str(error)), 503

    @aplicacion.errorhandler(Exception)
    def error_interno(error):
        aplicacion.logger.exception(error)
        return jsonify(error="Error interno del servidor."), 500

    return aplicacion
