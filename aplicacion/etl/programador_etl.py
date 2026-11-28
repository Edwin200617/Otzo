"""Programador: corre la sincronizacion ETL sola cada 3 minutos (ETL_CRON = "*/3 * * * *")."""
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from aplicacion.comun.configuracion import CRON_ETL, ZONA_HORARIA
from aplicacion.etl.sincronizacion_etl import sincronizar

_programador = None


def _corrida_automatica():
    resultado = sincronizar("automatica")
    motivo = f" - {resultado['motivo']}" if resultado.get("motivo") else ""
    print(f"[ETL programado] {resultado['resultado']}: {resultado.get('ventas', 0)} ventas, "
          f"{resultado.get('productos', 0)} productos, {resultado.get('operaciones', 0)} operaciones{motivo}")


def iniciar_programador():
    """ETL_CRON=off deja solo el boton manual."""
    global _programador
    if CRON_ETL == "off":
        print("Sincronización automática desactivada (ETL_CRON=off).")
        return
    _programador = BackgroundScheduler(timezone=ZONA_HORARIA)
    _programador.add_job(_corrida_automatica, CronTrigger.from_crontab(CRON_ETL, timezone=ZONA_HORARIA), id="etl", max_instances=1, coalesce=True)
    _programador.start()


def proxima_corrida():
    """Cuando toca la siguiente corrida automatica (para el dashboard)."""
    if not _programador:
        return None
    return _programador.get_job("etl").next_run_time


def detener_programador():
    if _programador:
        _programador.shutdown(wait=False)
