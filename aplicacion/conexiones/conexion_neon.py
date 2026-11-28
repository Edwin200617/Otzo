"""Conexion a PostgreSQL en Neon: la base principal y su copia espejo de respaldo.

- Principal (NEON_URL_PRINCIPAL): atiende todas las consultas.
- Respaldo (NEON_URL_RESPALDO): copia espejo. El ETL carga lo mismo en las dos
  (cada una con su propia marca de agua).

Si la principal se cae, las consultas pasan solas al respaldo. Cuando vuelve, no
recibe consultas todavia: el ETL la pone al dia en ese momento (le copia todo lo
que se guardo mientras estuvo caida) y, ya completa, las consultas regresan a ella.

Las 9 tablas, con sus llaves, indices, vistas y funciones, ya existen en las dos
bases: la API no crea ni modifica tablas.

Modelo (9 tablas normalizadas):
  clusters 1 ──< ventas >── 1 sucursales        clusters 1 ──< productos
                   │  └──── 1 clientes          clusters 1 ──< operaciones >── 1 productos
                   └──< venta_detalle >── 1 productos
  clusters 1 ── 1 estado_sincronizacion         historial_sincronizacion
"""
import threading
from urllib.parse import urlparse

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from aplicacion.comun.configuracion import DATOS_CLUSTERES, URL_NEON_PRINCIPAL, URL_NEON_RESPALDO
from aplicacion.comun.textos_legibles import ahora_utc

SEGUNDOS_ENTRE_REVISIONES = 15
SEGUNDOS_ESPERA_CONEXION = 6

TABLAS = ["clusters", "sucursales", "clientes", "productos", "ventas", "venta_detalle", "operaciones", "estado_sincronizacion", "historial_sincronizacion"]
# Tablas que llena la sincronizacion (para las metricas).
TABLAS_SINCRONIZADAS = ["clusters", "sucursales", "clientes", "productos", "ventas", "venta_detalle", "operaciones"]


class BaseNeon:
    def __init__(self, identificador, nombre, url):
        self.id = identificador
        self.nombre = nombre
        self.host = urlparse(url).hostname
        self.usuario = None
        self.estado = "desconocido"  # "disponible", "caida" o "poniendose_al_dia" (solo la principal)
        self.error = None
        self.caida_desde = None
        self.revisada = False
        self.conexiones = ConnectionPool(
            url,
            min_size=0,
            max_size=10,
            timeout=SEGUNDOS_ESPERA_CONEXION,
            kwargs={"row_factory": dict_row, "connect_timeout": SEGUNDOS_ESPERA_CONEXION},
            check=ConnectionPool.check_connection,
            open=True,
        )


BASE_PRINCIPAL = BaseNeon("principal", "Principal", URL_NEON_PRINCIPAL)
BASE_RESPALDO = BaseNeon("respaldo", "Respaldo", URL_NEON_RESPALDO) if URL_NEON_RESPALDO else None
BASES = [base for base in (BASE_PRINCIPAL, BASE_RESPALDO) if base]

_ultimo_cambio_de_base = None  # el ultimo cambio entre principal y respaldo, para mostrarlo
# Lo registra el ETL: pone al dia la base principal cuando vuelve.
al_volver_la_principal = None


def es_error_de_conexion(error):
    """True si el error significa "la base no responde" (y no "la consulta esta mal")."""
    if isinstance(error, (PoolTimeout, psycopg.OperationalError, OSError)):
        return True
    codigo = getattr(error, "sqlstate", None) or ""
    return codigo.startswith(("08", "57P0", "53300"))


def _avisar_cambio(texto):
    global _ultimo_cambio_de_base
    _ultimo_cambio_de_base = {"texto": texto, "hora": ahora_utc()}
    print(f"[PostgreSQL] {texto}")


def marcar_caida(base, error):
    if base.estado != "caida":
        base.caida_desde = ahora_utc()
        mensaje = str(error).strip()[:160]
        if base is BASE_PRINCIPAL and BASE_RESPALDO and BASE_RESPALDO.estado != "caida":
            _avisar_cambio(f"La base principal no responde ({mensaje[:120]}). Se usa la base de respaldo.")
        else:
            print(f"[PostgreSQL] La base {base.nombre.lower()} no responde: {mensaje}")
    base.estado = "caida"
    base.error = str(error).strip()[:300]


def respaldo_atiende():
    return BASE_RESPALDO is not None and BASE_RESPALDO.estado == "disponible"


def marcar_disponible(base):
    """La base respondio. Si es la principal y venia de estar caida, primero se pone al dia."""
    if base.estado == "poniendose_al_dia":
        return
    volvio = base.estado == "caida"
    base.error, base.caida_desde = None, None
    if volvio and base is BASE_PRINCIPAL and respaldo_atiende() and al_volver_la_principal:
        base.estado = "poniendose_al_dia"
        _avisar_cambio("La base principal volvió. El respaldo sigue atendiendo mientras el ETL pone al día a la principal.")
        threading.Thread(target=al_volver_la_principal, daemon=True).start()
        return
    base.estado = "disponible"
    if volvio and base is BASE_PRINCIPAL:
        _avisar_cambio("La base principal volvió. Las consultas regresan a ella.")
    elif volvio:
        print(f"[PostgreSQL] La base {base.nombre.lower()} volvió.")


def principal_al_dia():
    """El ETL termino de poner al dia a la principal: las consultas regresan a ella."""
    if BASE_PRINCIPAL.estado == "poniendose_al_dia":
        BASE_PRINCIPAL.estado = "disponible"
        _avisar_cambio("La base principal ya está al día. Las consultas regresan a ella.")


def base_activa():
    """La base que atiende las consultas: la principal mientras responda y este al dia."""
    if BASE_PRINCIPAL.estado in ("disponible", "desconocido") or not BASE_RESPALDO or BASE_RESPALDO.estado == "caida":
        return BASE_PRINCIPAL
    return BASE_RESPALDO


def base_responde(base):
    try:
        with base.conexiones.connection() as conexion:
            conexion.execute("SELECT 1")
        marcar_disponible(base)
        return True
    except Exception as error:
        if not es_error_de_conexion(error):
            raise
        marcar_caida(base, error)
        return False


def _ejecutar(base, sql, parametros):
    with base.conexiones.connection() as conexion:
        return conexion.execute(sql, parametros).fetchall()


def consultar(sql, parametros=None):
    """Ejecuta una consulta en la base activa y devuelve las filas como diccionarios.

    Si la base se cayo, la consulta se repite una vez en la otra.
    """
    base = base_activa()
    try:
        filas = _ejecutar(base, sql, parametros)
        if base.estado != "disponible":
            marcar_disponible(base)
        return filas
    except Exception as error:
        if not es_error_de_conexion(error):
            raise
        marcar_caida(base, error)
        otra = base_activa()
        if otra is base:
            raise
        return _ejecutar(otra, sql, parametros)


def estado_de_las_bases():
    """Que base atiende y como esta cada una (para /health y el dashboard)."""
    activa = base_activa()
    return {
        "activa": activa.id,
        "enRespaldo": activa is not BASE_PRINCIPAL,
        "principalPoniendoseAlDia": BASE_PRINCIPAL.estado == "poniendose_al_dia",
        "ultimoCambio": _ultimo_cambio_de_base,
        "bases": [
            {"id": base.id, "nombre": base.nombre, "host": base.host, "usuario": base.usuario, "estado": base.estado,
             "error": base.error, "caidaDesde": base.caida_desde, "activa": base is activa}
            for base in BASES
        ],
    }


def revisar_tablas_y_clusteres(base):
    """Comprueba que la base tenga sus 9 tablas y registra los 5 clusteres.

    Las llaves foraneas de ventas, productos y operaciones piden las filas de
    clusters; despues de vaciar las tablas, se vuelven a poner aqui.
    """
    with base.conexiones.connection() as conexion:
        fila = conexion.execute(
            "SELECT current_user AS usuario, array_agg(t) FILTER (WHERE to_regclass('public.' || t) IS NULL) AS faltan "
            "FROM unnest(%s::text[]) AS t",
            [TABLAS],
        ).fetchone()
        base.usuario = fila["usuario"]
        if fila["faltan"]:
            raise RuntimeError(f"a la base {base.nombre.lower()} le faltan tablas: {', '.join(fila['faltan'])}.")
        for cluster in DATOS_CLUSTERES:
            conexion.execute(
                "INSERT INTO clusters (id, nombre, host) VALUES (%s, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET nombre = EXCLUDED.nombre, host = COALESCE(EXCLUDED.host, clusters.host)",
                [cluster["id"], cluster["nombre"], cluster["host"]],
            )


def _vigilar_bases():
    """Cada 15 segundos revisa si las bases responden (asi la principal regresa sola)."""
    for base in BASES:
        base_responde(base)
    temporizador = threading.Timer(SEGUNDOS_ENTRE_REVISIONES, _vigilar_bases)
    temporizador.daemon = True
    temporizador.start()


def preparar_neon():
    """Al arrancar revisa las dos bases. Basta con que una responda; la otra se revisa cuando vuelva."""
    for base in BASES:
        try:
            revisar_tablas_y_clusteres(base)
            base.revisada = True
            marcar_disponible(base)
            print(f"PostgreSQL {base.nombre.lower()}: lista ({base.host}, usuario {base.usuario}).")
        except Exception as error:
            if not es_error_de_conexion(error):
                raise
            marcar_caida(base, error)
            print(f"PostgreSQL {base.nombre.lower()}: no responde ({str(error).strip()[:160]}).")
    if all(base.estado == "caida" for base in BASES):
        raise SystemExit("Ninguna base de PostgreSQL responde.")
    if not BASE_RESPALDO:
        print("PostgreSQL: sin base de respaldo (NEON_URL_RESPALDO vacía).")
    temporizador = threading.Timer(SEGUNDOS_ENTRE_REVISIONES, _vigilar_bases)
    temporizador.daemon = True
    temporizador.start()


def base_lista_para_cargar(base):
    """Antes de que el ETL cargue en una base: que responda y que este revisada."""
    if not base_responde(base):
        return False
    if not base.revisada:
        revisar_tablas_y_clusteres(base)
        base.revisada = True
    return True


def cerrar_neon():
    for base in BASES:
        base.conexiones.close()
