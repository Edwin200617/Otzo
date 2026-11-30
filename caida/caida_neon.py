r"""Simula la caida de la base principal de Neon apagando de verdad su computo.

Usa la API de Neon para desactivar el computo de la base principal: mientras esta
desactivado, Neon rechaza todas las conexiones y la API de Otzo pasa sola a la base
de respaldo. Al encenderlo, la API detecta que volvio, la pone al dia y regresa a ella.

Lo usan dos cosas:
- La API de Otzo (ruta /api/simulacion/caida-principal), que lo llama desde el boton
  del dashboard de los bots.
- La linea de comandos, desde la carpeta sistema-distribuido:
    .venv\Scripts\python.exe caida\caida_neon.py apagar
    .venv\Scripts\python.exe caida\caida_neon.py encender
    .venv\Scripts\python.exe caida\caida_neon.py estado

Necesita NEON_API_KEY en el .env (llave de la API de Neon). La base principal sale de
NEON_URL_PRINCIPAL.
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values

API_DE_NEON = "https://console.neon.tech/api/v2"
CONFIGURACION = dotenv_values(Path(__file__).resolve().parent.parent / ".env")


class ErrorDeNeon(RuntimeError):
    """Neon no respondio o no dio acceso al computo de la base principal."""


def pedir_a_neon(metodo, ruta, cuerpo=None):
    llave = CONFIGURACION.get("NEON_API_KEY")
    if not llave:
        raise ErrorDeNeon("Falta NEON_API_KEY en el .env (consola de Neon: Account settings -> API keys).")
    peticion = urllib.request.Request(
        API_DE_NEON + ruta, method=metodo, data=json.dumps(cuerpo).encode() if cuerpo else None,
        headers={"Authorization": f"Bearer {llave}", "Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            return json.loads(respuesta.read() or b"{}")
    except urllib.error.HTTPError as error:
        raise ErrorDeNeon(f"Neon respondió {error.code}: {error.read().decode('utf-8', 'replace')[:300]}") from None
    except urllib.error.URLError as error:
        raise ErrorDeNeon(f"No se pudo hablar con la API de Neon: {error.reason}") from None


def computo_de_la_principal():
    """El id del computo sale de la direccion de la base (ep-xxxx-pooler... -> ep-xxxx); el proyecto se busca."""
    host = urlparse(CONFIGURACION.get("NEON_URL_PRINCIPAL") or "").hostname or ""
    id_computo = host.split(".")[0].removesuffix("-pooler")
    if not id_computo.startswith("ep-"):
        raise ErrorDeNeon("No se encontró la base principal en NEON_URL_PRINCIPAL del .env.")
    # Los proyectos personales y los de cada organizacion de la cuenta.
    listas = ["/projects?limit=100"]
    for organizacion in pedir_a_neon("GET", "/users/me/organizations").get("organizations", []):
        listas.append(f"/projects?limit=100&org_id={organizacion['id']}")
    for lista in listas:
        for proyecto in pedir_a_neon("GET", lista).get("projects", []):
            for computo in pedir_a_neon("GET", f"/projects/{proyecto['id']}/endpoints").get("endpoints", []):
                if computo["id"] == id_computo:
                    return proyecto, computo
    raise ErrorDeNeon(f"La llave de Neon no tiene acceso al cómputo {id_computo}.")


def cambiar_principal(desactivada):
    proyecto, computo = computo_de_la_principal()
    pedir_a_neon("PATCH", f"/projects/{proyecto['id']}/endpoints/{computo['id']}", {"endpoint": {"disabled": desactivada}})
    if desactivada:
        return f"Base principal APAGADA ({proyecto['name']}, {computo['id']}). La API pasa al respaldo en unos segundos."
    return f"Base principal ENCENDIDA ({proyecto['name']}, {computo['id']}). En máximo ~30 s la API la pone al día y regresa a ella."


def apagar_principal():
    return cambiar_principal(True)


def encender_principal():
    return cambiar_principal(False)


def estado_principal():
    proyecto, computo = computo_de_la_principal()
    return {"apagada": bool(computo.get("disabled")), "estado": computo.get("current_state"),
            "proyecto": proyecto["name"], "computo": computo["id"]}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    orden = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if orden == "apagar":
            print(apagar_principal())
        elif orden == "encender":
            print(encender_principal())
        elif orden == "estado":
            e = estado_principal()
            print(f"Base principal {'APAGADA (rechaza conexiones)' if e['apagada'] else 'encendida'} · proyecto {e['proyecto']} · "
                  f"cómputo {e['computo']} · estado {e['estado']}")
        else:
            sys.exit("Uso: python caida/caida_neon.py apagar | encender | estado")
    except ErrorDeNeon as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
