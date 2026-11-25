// Estadisticas (GET /estadisticas): se calculan con SQL sobre PostgreSQL (Neon),
// no sobre MongoDB, para no cargar a los clusters donde se registran las ventas.
// Usan las funciones y la vista definidas en la base (ver db/postgres.js).
const { pool } = require('../db/postgres');

const PERIODOS = { 1: 1, 7: 7, 30: 30, 0: 0 }; // dias hacia atras; 0 = todo

async function estadisticas(dias) {
  const [sucursales, productos, clusters, clientes, marca] = await Promise.all([
    pool.query('SELECT * FROM ventas_por_sucursal($1)', [dias]),
    pool.query('SELECT * FROM productos_mas_vendidos($1, 10)', [dias]),
    pool.query('SELECT cluster_id, cluster, ventas, total::float8 AS total FROM vista_ventas_por_cluster ORDER BY cluster_id'),
    pool.query('SELECT count(*)::int AS n FROM clientes'),
    pool.query('SELECT max(ultima_sincronizacion) AS ultima FROM estado_sincronizacion'),
  ]);
  const ventas = sucursales.rows.reduce((t, s) => t + s.ventas, 0);
  const total = sucursales.rows.reduce((t, s) => t + s.total, 0);
  return {
    periodoDias: dias,
    ultimaSincronizacion: marca.rows[0].ultima,
    totales: {
      ventas,
      total: Math.round(total * 100) / 100,
      ticketPromedio: ventas ? Math.round((total / ventas) * 100) / 100 : 0,
      clientes: clientes.rows[0].n,
    },
    sucursales: sucursales.rows,
    productos: productos.rows,
    clusters: clusters.rows,
  };
}

module.exports = { estadisticas, PERIODOS };
