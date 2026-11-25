// Conexion a PostgreSQL (Neon): base relacional (SQL). Recibe lo que la
// sincronizacion (ETL) trae de los tres clusters de MongoDB y de aqui salen
// las estadisticas de gerencia.
//
// Modelo (9 tablas normalizadas):
//
//   clusters 1 ──< ventas >── 1 sucursales        clusters 1 ──< productos
//                    │  └──── 1 clientes          clusters 1 ──< operaciones >── 1 productos
//                    └──< venta_detalle >── 1 productos
//   clusters 1 ── 1 estado_sincronizacion         historial_sincronizacion
const { Pool } = require('pg');
const config = require('../config');

const esLocal = /@(localhost|127\.0\.0\.1)[:/]/.test(config.databaseUrl);

const pool = new Pool({
  connectionString: config.databaseUrl,
  // Neon exige SSL; una base local normalmente no lo usa.
  ssl: esLocal ? false : { rejectUnauthorized: true },
});

// Agrega una restriccion solo si todavia no existe (PostgreSQL no tiene
// "ADD CONSTRAINT IF NOT EXISTS").
async function restriccion(tabla, nombre, definicion) {
  await pool.query(`
    DO $$ BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '${nombre}' AND conrelid = '${tabla}'::regclass) THEN
        ALTER TABLE ${tabla} ADD CONSTRAINT ${nombre} ${definicion};
      END IF;
    END $$;`);
}

async function prepararPostgres() {
  // ---------- Catalogos ----------
  await pool.query(`
    -- De que cluster de MongoDB vino cada registro (trazabilidad).
    CREATE TABLE IF NOT EXISTS clusters (
      id     SMALLINT PRIMARY KEY,
      nombre TEXT NOT NULL,
      host   TEXT
    );

    CREATE TABLE IF NOT EXISTS sucursales (
      id     TEXT PRIMARY KEY,
      nombre TEXT NOT NULL
    );

    -- Clientes: en MongoDB el telefono viene dentro del documento de la venta;
    -- aqui cada cliente es una fila y la venta lo referencia.
    CREATE TABLE IF NOT EXISTS clientes (
      id            SERIAL PRIMARY KEY,
      telefono      TEXT NOT NULL UNIQUE,
      registrado_en TIMESTAMPTZ NOT NULL DEFAULT now()
    );
  `);
  for (const c of config.clusters) {
    await pool.query(
      `INSERT INTO clusters (id, nombre, host) VALUES ($1, $2, $3)
       ON CONFLICT (id) DO UPDATE SET nombre = EXCLUDED.nombre, host = COALESCE(EXCLUDED.host, clusters.host)`,
      [c.id, c.nombre, c.host]
    );
  }

  // ---------- Tablas de datos ----------
  await pool.query(`
    CREATE TABLE IF NOT EXISTS productos (
      id              TEXT PRIMARY KEY,
      cluster_id      SMALLINT NOT NULL DEFAULT 1,
      codigo          TEXT NOT NULL DEFAULT '',
      nombre          TEXT NOT NULL,
      precio          NUMERIC(12,2) NOT NULL DEFAULT 0,
      stock           INTEGER NOT NULL DEFAULT 0,
      version         INTEGER NOT NULL,
      eliminado       BOOLEAN NOT NULL DEFAULT FALSE,
      creado_en       TIMESTAMPTZ NOT NULL,
      actualizado_en  TIMESTAMPTZ NOT NULL,
      sincronizado_en TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    ALTER TABLE productos ADD COLUMN IF NOT EXISTS codigo TEXT NOT NULL DEFAULT '';
    ALTER TABLE productos ADD COLUMN IF NOT EXISTS cluster_id SMALLINT NOT NULL DEFAULT 1;

    CREATE TABLE IF NOT EXISTS ventas (
      id              TEXT PRIMARY KEY,
      cluster_id      SMALLINT NOT NULL DEFAULT 1,
      sucursal_id     TEXT NOT NULL REFERENCES sucursales(id),
      cliente_id      INTEGER,
      caja            INTEGER NOT NULL,
      cajero          TEXT NOT NULL,
      total           NUMERIC(12,2) NOT NULL,
      metodo_pago     TEXT NOT NULL,
      fecha           TIMESTAMPTZ NOT NULL,
      sincronizado_en TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    ALTER TABLE ventas ADD COLUMN IF NOT EXISTS cluster_id SMALLINT NOT NULL DEFAULT 1;
    ALTER TABLE ventas ADD COLUMN IF NOT EXISTS cliente_id INTEGER;
    ALTER TABLE ventas ADD COLUMN IF NOT EXISTS sincronizado_en TIMESTAMPTZ NOT NULL DEFAULT now();

    CREATE TABLE IF NOT EXISTS venta_detalle (
      venta_id    TEXT NOT NULL REFERENCES ventas(id),
      renglon     INTEGER NOT NULL,
      producto_id TEXT NOT NULL,
      codigo      TEXT NOT NULL,
      nombre      TEXT NOT NULL,
      precio      NUMERIC(12,2) NOT NULL,
      cantidad    INTEGER NOT NULL,
      importe     NUMERIC(12,2) NOT NULL,
      PRIMARY KEY (venta_id, renglon)
    );

    CREATE TABLE IF NOT EXISTS operaciones (
      id          TEXT PRIMARY KEY,
      cluster_id  SMALLINT NOT NULL DEFAULT 1,
      tipo        TEXT NOT NULL,
      producto_id TEXT NOT NULL,
      cliente     TEXT NOT NULL,
      fecha       TIMESTAMPTZ NOT NULL
    );
    ALTER TABLE operaciones ADD COLUMN IF NOT EXISTS cluster_id SMALLINT NOT NULL DEFAULT 1;
    -- Lo que se hizo, en palabras (viene del campo descripcion de MongoDB).
    ALTER TABLE operaciones ADD COLUMN IF NOT EXISTS descripcion TEXT;

    -- Hasta que momento ya se sincronizo cada cluster (la "marca de agua").
    CREATE TABLE IF NOT EXISTS estado_sincronizacion (
      id                    INTEGER PRIMARY KEY,
      ultima_sincronizacion TIMESTAMPTZ NOT NULL
    );
    -- Antes habia una sola marca (id = 1); ahora hay una por cluster.
    ALTER TABLE estado_sincronizacion DROP CONSTRAINT IF EXISTS estado_sincronizacion_id_check;

    -- Historial de cada corrida de sincronizacion.
    CREATE TABLE IF NOT EXISTS historial_sincronizacion (
      id          SERIAL PRIMARY KEY,
      inicio      TIMESTAMPTZ NOT NULL,
      fin         TIMESTAMPTZ NOT NULL,
      ventas      INTEGER NOT NULL DEFAULT 0,
      productos   INTEGER NOT NULL,
      operaciones INTEGER NOT NULL,
      resultado   TEXT NOT NULL,
      error       TEXT,
      detalle     JSONB,
      origen      TEXT
    );
    ALTER TABLE historial_sincronizacion ADD COLUMN IF NOT EXISTS ventas INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE historial_sincronizacion ADD COLUMN IF NOT EXISTS detalle JSONB;
    -- Quien lanzo la corrida: el programador (automatica) o el boton (manual).
    ALTER TABLE historial_sincronizacion ADD COLUMN IF NOT EXISTS origen TEXT;
    -- Corridas anteriores a esta columna: el programador siempre arranca en el segundo 0.
    UPDATE historial_sincronizacion SET origen = CASE WHEN extract(second FROM inicio) < 1 THEN 'automatica' ELSE 'manual' END WHERE origen IS NULL;
  `);

  // El telefono del cliente vivia en una columna de ventas: se pasa a la tabla
  // clientes (una fila por cliente) y la venta guarda solo la referencia.
  await pool.query(`
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM information_schema.columns
                 WHERE table_schema = 'public' AND table_name = 'ventas' AND column_name = 'telefono_cliente') THEN
        INSERT INTO clientes (telefono, registrado_en)
          SELECT telefono_cliente, min(fecha) FROM ventas WHERE telefono_cliente IS NOT NULL GROUP BY telefono_cliente
          ON CONFLICT (telefono) DO NOTHING;
        UPDATE ventas v SET cliente_id = c.id FROM clientes c
          WHERE v.telefono_cliente = c.telefono AND v.cliente_id IS NULL;
        ALTER TABLE ventas DROP COLUMN telefono_cliente;
      END IF;
    END $$;`);

  // ---------- Llaves foraneas ----------
  await restriccion('productos', 'productos_cluster_fk', 'FOREIGN KEY (cluster_id) REFERENCES clusters(id)');
  await restriccion('ventas', 'ventas_cluster_fk', 'FOREIGN KEY (cluster_id) REFERENCES clusters(id)');
  await restriccion('ventas', 'ventas_cliente_fk', 'FOREIGN KEY (cliente_id) REFERENCES clientes(id)');
  await restriccion('venta_detalle', 'venta_detalle_producto_fk', 'FOREIGN KEY (producto_id) REFERENCES productos(id)');
  await restriccion('operaciones', 'operaciones_cluster_fk', 'FOREIGN KEY (cluster_id) REFERENCES clusters(id)');
  await restriccion('operaciones', 'operaciones_producto_fk', 'FOREIGN KEY (producto_id) REFERENCES productos(id)');
  await restriccion('estado_sincronizacion', 'estado_sincronizacion_cluster_fk', 'FOREIGN KEY (id) REFERENCES clusters(id)');

  // ---------- Indices, vistas y funciones ----------
  await pool.query(`
    CREATE INDEX IF NOT EXISTS ventas_sucursal_fecha ON ventas (sucursal_id, fecha);
    CREATE INDEX IF NOT EXISTS ventas_fecha ON ventas (fecha);
    CREATE INDEX IF NOT EXISTS ventas_cluster ON ventas (cluster_id);
    CREATE INDEX IF NOT EXISTS ventas_cliente ON ventas (cliente_id) WHERE cliente_id IS NOT NULL;
    CREATE INDEX IF NOT EXISTS venta_detalle_producto ON venta_detalle (producto_id);
    CREATE INDEX IF NOT EXISTS productos_codigo ON productos (codigo);
    CREATE INDEX IF NOT EXISTS productos_cluster ON productos (cluster_id);
    CREATE INDEX IF NOT EXISTS operaciones_producto ON operaciones (producto_id);
    CREATE INDEX IF NOT EXISTS operaciones_fecha ON operaciones (fecha);

    CREATE OR REPLACE VIEW vista_ventas_por_sucursal AS
      SELECT s.id AS sucursal_id, s.nombre AS sucursal,
             COUNT(v.id)::int AS ventas,
             COALESCE(SUM(v.total), 0)::numeric(14,2) AS total,
             COALESCE(AVG(v.total), 0)::numeric(14,2) AS ticket_promedio,
             MAX(v.fecha) AS ultima_venta
      FROM sucursales s
      LEFT JOIN ventas v ON v.sucursal_id = s.id
      GROUP BY s.id, s.nombre;

    CREATE OR REPLACE VIEW vista_ventas_por_cluster AS
      SELECT c.id AS cluster_id, c.nombre AS cluster,
             COUNT(v.id)::int AS ventas,
             COALESCE(SUM(v.total), 0)::numeric(14,2) AS total,
             MAX(v.fecha) AS ultima_venta
      FROM clusters c
      LEFT JOIN ventas v ON v.cluster_id = c.id
      GROUP BY c.id, c.nombre;

    -- Ventas por sucursal de los ultimos p_dias dias (0 = todo el historial).
    CREATE OR REPLACE FUNCTION ventas_por_sucursal(p_dias integer DEFAULT 0)
    RETURNS TABLE (id text, nombre text, ventas integer, total double precision, ticket_promedio double precision)
    LANGUAGE sql STABLE AS $f$
      SELECT s.id, s.nombre,
             COUNT(v.id)::int,
             COALESCE(SUM(v.total), 0)::float8,
             COALESCE(AVG(v.total), 0)::float8
      FROM sucursales s
      LEFT JOIN ventas v ON v.sucursal_id = s.id
        AND (p_dias = 0 OR v.fecha >= now() - make_interval(days => p_dias))
      GROUP BY s.id, s.nombre
      ORDER BY 4 DESC, s.id
    $f$;

    -- Productos mas vendidos de los ultimos p_dias dias (0 = todo el historial).
    CREATE OR REPLACE FUNCTION productos_mas_vendidos(p_dias integer DEFAULT 0, p_limite integer DEFAULT 10)
    RETURNS TABLE (codigo text, nombre text, unidades integer, importe double precision)
    LANGUAGE sql STABLE AS $f$
      SELECT d.codigo, d.nombre, SUM(d.cantidad)::int, SUM(d.importe)::float8
      FROM venta_detalle d
      JOIN ventas v ON v.id = d.venta_id
      WHERE p_dias = 0 OR v.fecha >= now() - make_interval(days => p_dias)
      GROUP BY d.codigo, d.nombre
      ORDER BY 3 DESC, 4 DESC
      LIMIT p_limite
    $f$;
  `);
}

// Tablas que mantiene la sincronizacion (para las metricas).
const TABLAS_SINCRONIZADAS = ['clusters', 'sucursales', 'clientes', 'productos', 'ventas', 'venta_detalle', 'operaciones'];

module.exports = { pool, prepararPostgres, TABLAS_SINCRONIZADAS };
