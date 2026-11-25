// Consultas y monitoreo de la API.
//
//   Consultas                Monitoreo
//   GET /estadisticas        GET /clusters
//   GET /sincronizacion      GET /usuarios
//   GET /health              GET /metrics
//   GET /sincronizacion/pendientes   GET /sincronizacion/historial
//   GET /transformacion/ejemplo    GET /movimientos
//
// Las mismas rutas responden tambien bajo /api (por ejemplo /api/health).
const express = require('express');
const config = require('../config');
const mongo = require('../db/mongo');
const { pool, TABLAS_SINCRONIZADAS } = require('../db/postgres');
const enrutador = require('../enrutador');
const sync = require('../sync/syncService');
const { proximaCorrida } = require('../sync/scheduler');
const consultas = require('../sync/consultas');
const { estadisticas, PERIODOS } = require('./reportes');

const router = express.Router();
const arranque = Date.now();

// Guarda el resultado unos segundos: varias pantallas consultando a la vez no
// repiten los conteos contra las bases.
function conCache(ms, calcular) {
  let valor = null;
  let cuando = 0;
  let enCurso = null;
  return () => {
    if (valor && Date.now() - cuando < ms) return Promise.resolve(valor);
    if (!enCurso) {
      enCurso = calcular()
        .then((v) => { valor = v; cuando = Date.now(); return v; })
        .finally(() => { enCurso = null; });
    }
    return enCurso;
  };
}

const COLECCIONES = ['ventas', 'productos', 'operaciones', 'sucursales'];
const conteosMongo = conCache(2000, async () => {
  const clusters = await Promise.all(
    mongo.disponibles().map(async (c) => {
      const n = await Promise.all(COLECCIONES.map((col) => c.db.collection(col).estimatedDocumentCount()));
      const fila = { cluster: c.id };
      COLECCIONES.forEach((col, i) => { fila[col] = n[i]; });
      fila.total = n.reduce((a, b) => a + b, 0);
      return fila;
    })
  );
  return { total: clusters.reduce((t, c) => t + c.total, 0), clusters };
});

const conteosPostgres = conCache(2000, async () => {
  const sql = TABLAS_SINCRONIZADAS.map((t) => `SELECT $$${t}$$ AS tabla, count(*)::int AS filas FROM ${t}`).join(' UNION ALL ');
  const { rows } = await pool.query(sql);
  return { total: rows.reduce((t, r) => t + r.filas, 0), tablas: rows };
});

const pendientes = conCache(1500, () => sync.pendientes());
const estadoGuardado = conCache(1000, () => sync.estado());

// El historial puede venir de la cache, pero "en ejecucion" se lee siempre en vivo.
async function estadoSync() {
  const e = await estadoGuardado();
  const enCurso = sync.etl.enCurso;
  const estado = enCurso ? 'en_ejecucion' : e.ultimoResultado && e.ultimoResultado !== 'OK' ? 'error' : 'sincronizado';
  return { ...e, enCurso, estado };
}

// ---------- Consultas ----------
router.get('/health', async (req, res) => {
  const [postgresql, mongodb] = await Promise.all([
    pool.query('SELECT 1').then(() => ({ ok: true }), (e) => ({ ok: false, error: e.message })),
    Promise.all(
      mongo.clusters.map(async (c) => {
        if (c.estado !== 'conectado') return { cluster: c.id, nombre: c.nombre, ok: false, estado: c.estado, error: c.error };
        const t = Date.now();
        try {
          await c.db.command({ ping: 1 });
          return { cluster: c.id, nombre: c.nombre, ok: true, estado: 'conectado', latenciaMs: Date.now() - t };
        } catch (e) {
          return { cluster: c.id, nombre: c.nombre, ok: false, estado: 'error', error: e.message };
        }
      })
    ),
  ]);
  const algunCluster = mongodb.some((c) => c.ok);
  const todos = mongodb.every((c) => c.ok);
  const ok = postgresql.ok && algunCluster;
  res.status(ok ? 200 : 503).json({
    estado: !ok ? 'error' : todos ? 'ok' : 'degradado',
    hora: new Date(),
    uptimeSegundos: Math.round((Date.now() - arranque) / 1000),
    api: { ok: true },
    postgresql,
    mongodb,
    scheduler: { cron: config.syncCron, zona: config.syncZona, enEjecucion: sync.etl.enCurso },
  });
});

router.get('/estadisticas', async (req, res) => {
  const dias = PERIODOS[req.query.dias === undefined ? 0 : req.query.dias];
  if (dias === undefined) return res.status(400).json({ error: 'Periodo inválido: usa dias=0, 1, 7 o 30.' });
  res.json(await estadisticas(dias));
});

router.get('/sincronizacion', async (req, res) => {
  const [estado, pend] = await Promise.all([estadoSync(), pendientes()]);
  res.json({
    ...estado,
    programacion: { cron: config.syncCron, zona: config.syncZona, proxima: proximaCorrida(), traslapeSegundos: config.syncTraslapeMs / 1000 },
    pendientes: pend,
  });
});

// Lo que falta por copiar, movimiento por movimiento: que se hizo, que cliente
// (bot) lo hizo y en que cluster quedo guardado.
router.get('/sincronizacion/pendientes', async (req, res) => res.json(await consultas.pendientesDetalle()));

// Las corridas del ETL agrupadas por hora (?horas=24).
router.get('/sincronizacion/historial', async (req, res) => res.json(await consultas.historialPorHora(req.query.horas)));

// Una venta real: su documento JSON en MongoDB y las filas que genero en PostgreSQL (?n=0, 1, 2...).
router.get('/transformacion/ejemplo', async (req, res) => {
  const ejemplo = await consultas.ejemploTransformacion(req.query.n);
  if (!ejemplo) return res.status(404).json({ error: 'Todavía no hay ventas sincronizadas para mostrar.' });
  res.json(ejemplo);
});

// Que registro quedo en que cluster, de 20 en 20 (?cluster=1&tipo=venta&q=bot-4&pagina=2).
router.get('/movimientos', async (req, res) => res.json(await consultas.movimientos(req.query)));

// ---------- Monitoreo ----------
router.get('/clusters', async (req, res) => {
  const [docs, pend] = await Promise.all([conteosMongo(), pendientes()]);
  const clusters = enrutador.resumenClusters().map((c) => ({
    ...c,
    documentos: (docs.clusters.find((d) => d.cluster === c.id) || {}).total || 0,
    pendientes: (pend.clusters.find((p) => p.cluster === c.id) || {}).total || 0,
  }));
  res.json({
    capacidadPorCluster: enrutador.CAPACIDAD,
    usuariosActivos: clusters.reduce((t, c) => t + c.usuarios.length, 0),
    clustersActivos: clusters.filter((c) => c.estado === 'activo').length,
    clustersConectados: clusters.filter((c) => c.estado === 'activo' || c.estado === 'en_espera').length,
    clusters,
  });
});

router.get('/usuarios', (req, res) => {
  const usuarios = enrutador.usuarios();
  res.json({
    activos: usuarios.length,
    capacidadTotal: enrutador.CAPACIDAD * mongo.clusters.length,
    inactivoTrasSegundos: config.usuarioActivoMs / 1000,
    usuarios,
  });
});

router.get('/metrics', async (req, res) => {
  const [docs, filas, pend, estado] = await Promise.all([conteosMongo(), conteosPostgres(), pendientes(), estadoSync()]);
  const clusters = enrutador.resumenClusters();
  res.json({
    mongodb: {
      documentosTotales: docs.total,
      documentosSincronizados: Math.max(0, docs.total - pend.total),
      documentosPendientes: pend.total,
      clustersActivos: clusters.filter((c) => c.estado === 'activo').length,
      clustersConectados: clusters.filter((c) => c.estado === 'activo' || c.estado === 'en_espera').length,
      clustersTotales: clusters.length,
      usuariosConectados: clusters.reduce((t, c) => t + c.usuarios.length, 0),
      porCluster: docs.clusters,
    },
    postgresql: {
      registrosTotales: filas.total,
      tablasSincronizadas: filas.tablas.length,
      tablas: filas.tablas,
      erroresDeCarga: estado.erroresDeCarga,
      ultimaSincronizacion: estado.ultimaSincronizacion,
    },
    sincronizacion: { estado: estado.estado, enEjecucion: estado.enCurso, proxima: proximaCorrida(), cron: config.syncCron },
    api: { ...enrutador.totales, uptimeSegundos: Math.round((Date.now() - arranque) / 1000) },
  });
});

module.exports = router;
