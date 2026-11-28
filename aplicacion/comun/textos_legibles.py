"""Textos en palabras que se guardan junto a cada documento de MongoDB.

Asi, al abrir un documento en Atlas se entiende que se hizo y a que hora (hora
local). La fecha real sigue guardandose en UTC (fecha, createdAt, updatedAt):
con ella trabajan el ETL y las consultas.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aplicacion.comun.configuracion import ZONA_HORARIA

ZONA_LOCAL = ZoneInfo(ZONA_HORARIA)


def ahora_utc():
    """Momento actual en UTC, con milisegundos (la precision que guarda MongoDB)."""
    momento = datetime.now(timezone.utc)
    return momento.replace(microsecond=momento.microsecond // 1000 * 1000)


def fecha_local(momento=None):
    """2026-11-20 15:19:57, en la hora de Cancun."""
    return (momento or ahora_utc()).astimezone(ZONA_LOCAL).strftime("%Y-%m-%d %H:%M:%S")


def dinero(cantidad):
    return f"${float(cantidad or 0):.2f}"


def dinero_con_miles(cantidad):
    return f"${float(cantidad or 0):,.2f}"


def nombre_con_codigo(producto):
    codigo = producto.get("codigo")
    return f"{producto['nombre']} ({codigo})" if codigo else producto["nombre"]


def piezas(cantidad):
    return f"{cantidad} pieza{'' if cantidad == 1 else 's'}"


def articulos(cantidad):
    return f"{cantidad} artículo{'' if cantidad == 1 else 's'}"


def piezas_vendidas(cantidad):
    return "se vendió 1 pieza" if cantidad == 1 else f"se vendieron {cantidad} piezas"


def folio(id_documento):
    """Folio corto de una venta: los ultimos 8 caracteres de su _id."""
    return str(id_documento)[-8:].upper()


def total_de_piezas(renglones):
    return sum(renglon.get("cantidad", 0) for renglon in renglones or [])


def lista_de_renglones(renglones):
    return ", ".join(f"{renglon['cantidad']} × {renglon['nombre']} ({dinero(renglon['importe'])})" for renglon in renglones or [])


def diferencias(antes, despues):
    """Lo que cambio entre dos versiones de un producto."""
    cambios = []
    if antes.get("nombre") != despues.get("nombre"):
        cambios.append(f"nombre de «{antes.get('nombre')}» a «{despues.get('nombre')}»")
    if (antes.get("codigo") or "") != (despues.get("codigo") or ""):
        cambios.append(f"código de {antes.get('codigo') or 'ninguno'} a {despues.get('codigo')}")
    if float(antes.get("precio") or 0) != float(despues.get("precio") or 0):
        cambios.append(f"precio de {dinero(antes.get('precio'))} a {dinero(despues.get('precio'))}")
    if int(antes.get("stock") or 0) != int(despues.get("stock") or 0):
        cambios.append(f"existencia de {antes.get('stock')} a {piezas(despues.get('stock'))}")
    return ", ".join(cambios) if cambios else "sin cambios en los datos"


# ---------- Coleccion operaciones: que se hizo con el catalogo ----------
def operacion_alta(producto):
    return f"Alta de {nombre_con_codigo(producto)} a {dinero(producto['precio'])}, {piezas(producto['stock'])}"


def operacion_baja(producto):
    return f"Baja de {nombre_con_codigo(producto)}"


def operacion_cambio(antes, despues):
    return f"Cambio en {nombre_con_codigo(despues)}: {diferencias(antes, despues)}"


def operacion_ajuste_stock(producto, cantidad):
    accion = f"Resurtido de {piezas(cantidad)}" if cantidad > 0 else f"Ajuste de -{piezas(-cantidad)}"
    return f"{accion} en {nombre_con_codigo(producto)}: existencia de {producto['stock']} a {piezas(producto['stock'] + cantidad)}"


# ---------- Coleccion ventas ----------
def descripcion_venta(venta):
    pago = "con tarjeta" if venta["metodoPago"] == "tarjeta" else "en efectivo"
    return (
        f"Venta de {articulos(total_de_piezas(venta['items']))} por {dinero(venta['total'])} en "
        f"{venta.get('sucursalNombre') or venta['sucursalId']}, caja {venta['caja']}, cobrada {pago} "
        f"por {venta['cajero']}: {lista_de_renglones(venta['items'])}"
    )


# ---------- Campo ultimoCambio de un producto (sin el nombre: ya esta en el documento) ----------
def ultimo_cambio_alta(producto):
    return f"Alta en el catálogo a {dinero(producto['precio'])} con {piezas(producto['stock'])}"


def ultimo_cambio_edicion(antes, despues):
    return f"Cambio de {diferencias(antes, despues)}"


ULTIMO_CAMBIO_BAJA = "Baja del catálogo"


def ultimo_cambio_devolucion(cantidad):
    return f"Se regresaron {piezas(cantidad)} porque la venta no se completó por falta de existencia de otro producto"
