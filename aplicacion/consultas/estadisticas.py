"""Estadisticas de gerencia (GET /estadisticas).

Se calculan con SQL sobre PostgreSQL, no sobre MongoDB, para no cargar a los
clusteres donde se registran las ventas. Usan las funciones y la vista de la base.
"""
from aplicacion.conexiones.conexion_neon import consultar

PERIODOS_VALIDOS = {"0": 0, "1": 1, "7": 7, "30": 30}  # dias hacia atras; 0 = todo


def calcular_estadisticas(dias):
    sucursales = consultar("SELECT * FROM ventas_por_sucursal(%s)", [dias])
    productos = consultar("SELECT * FROM productos_mas_vendidos(%s, 10)", [dias])
    clusteres = consultar("SELECT cluster_id, cluster, ventas, total::float8 AS total FROM vista_ventas_por_cluster ORDER BY cluster_id")
    clientes = consultar("SELECT count(*)::int AS n FROM clientes")[0]["n"]
    ultima = consultar("SELECT max(ultima_sincronizacion) AS ultima FROM estado_sincronizacion")[0]["ultima"]
    ventas = sum(fila["ventas"] for fila in sucursales)
    total = sum(fila["total"] for fila in sucursales)
    return {
        "periodoDias": dias,
        "ultimaSincronizacion": ultima,
        "totales": {"ventas": ventas, "total": round(total, 2), "ticketPromedio": round(total / ventas, 2) if ventas else 0, "clientes": clientes},
        "sucursales": sucursales,
        "productos": productos,
        "clusters": clusteres,
    }
