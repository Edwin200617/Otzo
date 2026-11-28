"""Configuracion de la API.

De .env solo se leen las conexiones, el puerto y la frecuencia del ETL:
    PUERTO_API, MONGODB_BASE, MONGODB_USUARIO, MONGODB_CONTRASENA,
    MONGODB_HOST_1 a MONGODB_HOST_5,
    NEON_URL_PRINCIPAL, NEON_URL_RESPALDO y ETL_CRON.
Lo demas son valores fijos del proyecto (abajo).
"""
import os
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

CARPETA_PROYECTO = Path(__file__).resolve().parents[2]
load_dotenv(CARPETA_PROYECTO / ".env")

PUERTO_API = int(os.getenv("PUERTO_API") or 3000)

# ---------- MongoDB Atlas: cinco clusteres ----------
# Los cinco usan el mismo usuario (user1, rol mongo_user) con la misma contrasena;
# solo cambia la direccion de cada uno.
NOMBRE_BASE_MONGO = os.getenv("MONGODB_BASE") or "sistema"
USUARIO_MONGO = os.getenv("MONGODB_USUARIO") or ""
CONTRASENA_MONGO = os.getenv("MONGODB_CONTRASENA") or ""
CANTIDAD_CLUSTERES = 5


def _datos_de_cluster(numero):
    host = os.getenv(f"MONGODB_HOST_{numero}") or None
    uri = None
    if host and USUARIO_MONGO and CONTRASENA_MONGO:
        uri = (
            f"mongodb+srv://{quote(USUARIO_MONGO, safe='')}:{quote(CONTRASENA_MONGO, safe='')}"
            f"@{host}/?retryWrites=true&w=majority&appName=Otzo"
        )
    return {"id": numero, "nombre": f"Cluster Mongo #{numero}", "host": host, "usuario": USUARIO_MONGO or None, "uri": uri}


DATOS_CLUSTERES = [_datos_de_cluster(numero) for numero in range(1, CANTIDAD_CLUSTERES + 1)]

# Usuarios activos que atiende cada cluster: 1-20 -> #1, 21-40 -> #2, ..., 81-100 -> #5.
CAPACIDAD_POR_CLUSTER = [20] * CANTIDAD_CLUSTERES
# Un cliente cuenta como "usuario activo" si hizo una peticion en los ultimos 15 segundos.
SEGUNDOS_USUARIO_ACTIVO = 15

# ---------- PostgreSQL en Neon: la base principal y su copia espejo ----------
URL_NEON_PRINCIPAL = os.getenv("NEON_URL_PRINCIPAL")
URL_NEON_RESPALDO = os.getenv("NEON_URL_RESPALDO") or None

# ---------- Sincronizacion ETL ----------
# Automatica cada 3 minutos (formato cron). "off" la desactiva.
CRON_ETL = os.getenv("ETL_CRON") or "*/3 * * * *"
# Zona horaria del programador y de las fechas legibles.
ZONA_HORARIA = "America/Cancun"
# Cada sincronizacion relee 2 minutos hacia atras. Una venta toma su fecha antes
# de terminar de guardarse; sin este traslape, una corrida que arrancara en ese
# hueco la dejaria fuera para siempre. La carga ignora lo repetido.
SEGUNDOS_TRASLAPE_ETL = 120

if not URL_NEON_PRINCIPAL:
    raise SystemExit("Falta NEON_URL_PRINCIPAL en .env (la base principal de Neon).")
