"""Validacion estricta de lo que llega a la API: nunca se confia en el cliente.

Cada funcion devuelve el valor limpio o None si no cumple.
"""
import re

LETRAS = "A-Za-zÁÉÍÓÚÜÑáéíóúüñ"
# Solo letras, con un espacio entre palabras (nombres de personas).
PATRON_SOLO_LETRAS = re.compile(rf"^[{LETRAS}]+(?: [{LETRAS}]+)*$")
# Letras, numeros y puntuacion basica (nombres de productos).
PATRON_NOMBRE_PRODUCTO = re.compile(rf"^[{LETRAS}0-9]+(?:[ .,\-/%][{LETRAS}0-9]+|[.%])*$")


def a_texto(valor):
    """Un numero de JSON se revisa como texto, igual que si hubiera llegado escrito."""
    if isinstance(valor, bool):
        return None
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    if isinstance(valor, (int, float)):
        return str(valor)
    return valor


def entero(valor, minimo, maximo):
    """Entero sin signo, sin letras ni decimales, dentro de [minimo, maximo]."""
    texto = a_texto(valor)
    if not isinstance(texto, str) or not re.fullmatch(r"\d{1,9}", texto):
        return None
    numero = int(texto)
    return numero if minimo <= numero <= maximo else None


def centavos(valor, maximo_digitos_enteros):
    """Cantidad de dinero con maximo 2 decimales, devuelta en centavos (entero) para no perder precision."""
    texto = a_texto(valor)
    if not isinstance(texto, str) or not re.fullmatch(rf"\d{{1,{maximo_digitos_enteros}}}(?:\.\d{{1,2}})?", texto):
        return None
    parte_entera, _, parte_decimal = texto.partition(".")
    return int(parte_entera) * 100 + int(parte_decimal.ljust(2, "0"))


def digitos_exactos(valor, cantidad):
    """Exactamente `cantidad` digitos (codigo de barras, telefono)."""
    return valor if isinstance(valor, str) and re.fullmatch(rf"\d{{{cantidad}}}", valor) else None


def solo_letras(valor, minimo, maximo):
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    return texto if minimo <= len(texto) <= maximo and PATRON_SOLO_LETRAS.fullmatch(texto) else None


def nombre_producto(valor, minimo, maximo):
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    return texto if minimo <= len(texto) <= maximo and PATRON_NOMBRE_PRODUCTO.fullmatch(texto) else None


def es_id_mongo(valor):
    return isinstance(valor, str) and re.fullmatch(r"[0-9a-f]{24}", valor) is not None
