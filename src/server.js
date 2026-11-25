// Otzo - Servidor de aplicacion (procesamiento centralizado) y API REST.
//
//   Clientes (bots)         ->  API REST  ->  3 clusters de MongoDB Atlas
//                                                   |  ETL cada 3 minutos
//                                                   v
//                                             PostgreSQL (Neon)
const express = require('express');
const config = require('./config');
const { conectarMongo, cerrarMongo, clusters } = require('./db/mongo');
const { pool, prepararPostgres } = require('./db/postgres');
const { SUCURSALES, CAJAS_POR_SUCURSAL } = require('./sucursales');
const enrutador = require('./enrutador');
const rutasProductos = require('./routes/productos');
const rutasVentas = require('./routes/ventas');
const rutasMonitoreo = require('./routes/monitoreo');
const { sincronizar } = require('./sync/syncService');
const { iniciarProgramador } = require('./sync/scheduler');

const app = express();
app.use(express.json({ limit: '100kb' }));

// Registro de peticiones en la ventana de la API: una linea por peticion, con
// la hora, el cliente (bot), el metodo, la ruta, la respuesta, el cluster y el
// tiempo. LOG_PETICIONES=todas muestra tambien las consultas automaticas del
// panel (cada segundo) y LOG_PETICIONES=no lo apaga.
const modoLog = String(process.env.LOG_PETICIONES || 'si').toLowerCase();
const COLOR = { GET: 36, POST: 32, PUT: 33, DELETE: 31 };
const pinta = (codigo, texto) => `\x1b[${codigo}m${texto}\x1b[0m`;
app.use((req, res, next) => {
  if (modoLog === 'no') return next();
  const inicio = process.hrtime.bigint();
  res.on('finish', () => {
    const cliente = req.get('X-Cliente') || '';
    // Consultas automaticas: GET sin X-Cliente que no vienen de un navegador (el panel las hace cada segundo).
    const automatica = !cliente && req.method === 'GET' && (req.get('X-Segundo-Plano') === '1' || !/Mozilla/i.test(req.get('User-Agent') || ''));
    if (automatica && modoLog !== 'todas') return;
    const ms = Number(process.hrtime.bigint() - inicio) / 1e6;
    const hora = new Date().toLocaleTimeString('es-MX', { hour12: false });
    const quien = cliente || (/Mozilla/i.test(req.get('User-Agent') || '') ? 'navegador' : 'sistema');
    const estado = res.statusCode >= 500 ? pinta(31, res.statusCode) : res.statusCode >= 400 ? pinta(33, res.statusCode) : pinta(32, res.statusCode);
    const cluster = res.get('X-Cluster') ? `cluster ${res.get('X-Cluster')}` : '';
    console.log(`${hora}  ${quien.padEnd(9)}  ${pinta(COLOR[req.method] || 37, req.method.padEnd(6))}  ${req.originalUrl.slice(0, 40).padEnd(40)}  ${estado}  ${cluster.padEnd(9)}  ${ms.toFixed(0).padStart(5)} ms`);
  });
  next();
});

// La raiz describe la API. Aqui no hay paginas web: los clientes son los bots.
app.get('/', (req, res) => res.json({
  nombre: 'API REST de Otzo',
  catalogos: ['GET /api/productos', 'POST /api/productos', 'PUT /api/productos/:id', 'DELETE /api/productos/:id', 'GET /api/ventas', 'POST /api/ventas', 'GET /api/sucursales'],
  consultas: ['GET /estadisticas', 'GET /sincronizacion', 'GET /sincronizacion/pendientes', 'GET /sincronizacion/historial', 'GET /transformacion/ejemplo', 'GET /movimientos'],
  monitoreo: ['GET /health', 'GET /clusters', 'GET /usuarios', 'GET /metrics'],
  sincronizar: 'POST /api/sync',
}));

// ---------- Catalogos (CRUD) ----------
// El enrutador detecta al cliente (X-Cliente) y redirige sus operaciones al
// cluster de MongoDB que le corresponde segun los usuarios activos.
app.get('/api/sucursales', (req, res) => res.json({ sucursales: SUCURSALES, cajas: CAJAS_POR_SUCURSAL }));
app.use('/api/productos', enrutador.enrutar, rutasProductos); // GET, POST, PUT, DELETE
app.use('/api/ventas', enrutador.enrutar, rutasVentas);       // GET, POST

// Un cliente avisa que termino: libera su lugar sin esperar a que caduque.
app.post('/api/sesion/salir', (req, res) => {
  enrutador.salir(String(req.get('X-Cliente') || '').slice(0, 100));
  res.status(204).end();
});

// ---------- Consultas y monitoreo ----------
// /estadisticas, /sincronizacion, /health, /clusters, /usuarios y /metrics
// (tambien bajo /api).
app.use('/', rutasMonitoreo);
app.use('/api', rutasMonitoreo);

// Inicio manual del ETL (ademas del automatico, cada 3 minutos).
app.post('/api/sync', async (req, res) => res.json(await sincronizar('manual')));

app.use('/api', (req, res) => res.status(404).json({ error: 'Ruta no encontrada.' }));

// Manejo central de errores.
app.use((err, req, res, next) => {
  if (err.type === 'entity.parse.failed') return res.status(400).json({ error: 'Datos inválidos.' });
  if (err.status === 503) return res.status(503).json({ error: err.message });
  console.error(err);
  res.status(500).json({ error: 'Error interno del servidor.' });
});

async function iniciar() {
  await conectarMongo();
  await prepararPostgres();
  const tarea = iniciarProgramador();
  const servidor = app.listen(config.port, () => {
    console.log(`API REST de Otzo lista en http://localhost:${config.port}`);
    const conectados = clusters.filter((c) => c.estado === 'conectado').length;
    console.log(`Clusters de MongoDB conectados: ${conectados} de ${clusters.length} (${config.capacidadCluster} usuarios activos por cluster).`);
    console.log(`Sincronizacion ETL automatica: "${config.syncCron}" (${config.syncZona}), mas el boton "Sincronizar ahora".`);
  });

  const apagar = async () => {
    tarea.stop();
    servidor.close();
    await cerrarMongo().catch(() => {});
    await pool.end().catch(() => {});
    process.exit(0);
  };
  process.on('SIGINT', apagar);
  process.on('SIGTERM', apagar);
}

iniciar().catch((err) => {
  console.error('No se pudo iniciar el servidor:', err.message);
  process.exit(1);
});
