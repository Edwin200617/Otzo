"""Datos fijos de la cadena: sucursales, cajas y catalogo base de productos."""

SUCURSALES = [
    {"id": "S01", "nombre": "Otzo Centro"},
    {"id": "S02", "nombre": "Otzo Norte"},
    {"id": "S03", "nombre": "Otzo Sur"},
    {"id": "S04", "nombre": "Otzo Universidad"},
    {"id": "S05", "nombre": "Otzo Plaza"},
]
CAJAS_POR_SUCURSAL = 4

# Productos con los que arranca un cluster vacio: (codigo de barras, nombre, precio, stock).
CATALOGO_BASE = [
    ("7501000000011", "Refresco de cola 600 ml", 19.5, 120),
    ("7501000000028", "Agua natural 1 L", 14, 150),
    ("7501000000035", "Café americano 12 oz", 24, 80),
    ("7501000000042", "Papas fritas 45 g", 18, 90),
    ("7501000000059", "Galletas de chocolate", 21.5, 70),
    ("7501000000066", "Pan dulce", 12, 60),
    ("7501000000073", "Sándwich de jamón", 39, 30),
    ("7501000000080", "Leche entera 1 L", 28.5, 50),
    ("7501000000097", "Bebida energizante 473 ml", 42, 40),
    ("7501000000103", "Chicles de menta", 9.5, 200),
]
