"""Arranca la API REST de Otzo: python iniciar_api.py

1. Conecta los 3 clusteres de MongoDB Atlas.
2. Revisa las dos bases de PostgreSQL en Neon (principal y respaldo).
3. Programa el ETL cada 3 minutos.
4. Atiende peticiones en http://localhost:3000 (con varios hilos a la vez).
"""
import logging
import sys

from waitress import serve

from aplicacion.conexiones.conexion_mongo import CLUSTERES, cerrar_mongo, clusteres_disponibles, conectar_mongo
from aplicacion.conexiones.conexion_neon import cerrar_neon, preparar_neon
from aplicacion.comun.configuracion import CAPACIDAD_POR_CLUSTER, CRON_ETL, PUERTO_API, ZONA_HORARIA
from aplicacion.etl.programador_etl import detener_programador, iniciar_programador
from aplicacion.rutas.servidor_api import crear_aplicacion

HILOS_DE_ATENCION = 32


def main():
    # Los acentos se ven bien aunque la salida vaya a un archivo.
    sys.stdout.reconfigure(encoding="utf-8")
    conectar_mongo()
    preparar_neon()
    iniciar_programador()
    aplicacion = crear_aplicacion()
    print(f"API REST de Otzo lista en http://localhost:{PUERTO_API}")
    print(f"Clusters de MongoDB conectados: {len(clusteres_disponibles())} de {len(CLUSTERES)} "
          f"(capacidad {' / '.join(map(str, CAPACIDAD_POR_CLUSTER))} usuarios activos).")
    print(f'Sincronización ETL automática: "{CRON_ETL}" ({ZONA_HORARIA}), más el botón "Sincronizar ahora".', flush=True)
    logging.getLogger("waitress").setLevel(logging.ERROR)
    # Cuando una base de Neon no responde, la API ya lo avisa con su propio mensaje.
    logging.getLogger("psycopg.pool").setLevel(logging.ERROR)
    try:
        # "*" escucha en IPv4 e IPv6: en Windows, "localhost" prueba primero IPv6 y,
        # si la API solo escuchara en IPv4, cada peticion tardaria 2 segundos de mas.
        serve(aplicacion, listen=f"*:{PUERTO_API}", threads=HILOS_DE_ATENCION, ident="Otzo")
    finally:
        detener_programador()
        cerrar_mongo()
        cerrar_neon()


if __name__ == "__main__":
    main()
