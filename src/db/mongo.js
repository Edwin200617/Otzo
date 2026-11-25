// Conexion a MongoDB Atlas (NoSQL): tres clusters independientes.
//
// Cada cluster guarda las mismas colecciones (ventas, productos, operaciones y
// sucursales) y atiende a un grupo de usuarios: el enrutador decide a cual va
// cada cliente segun cuantos usuarios hay activos. La sincronizacion (ETL) lee
// de los tres y junta todo en PostgreSQL.
const { MongoClient } = require('mongodb');
const config = require('../config');
const { SUCURSALES } = require('../sucursales');
const CATALOGO_BASE = require('../catalogoBase');

const clusters = config.clusters.map((c) => ({
  ...c,
  estado: c.uri ? 'desconectado' : 'sin_configurar',
  error: c.uri ? null : 'Falta su conexión en .env (MONGODB_CONTRASENA y MONGODB_HOST_' + c.id + ').',
  client: null,
  db: null,
  peticiones: 0,
  conectadoDesde: null,
}));

// Convierte el error del controlador en una explicacion que se pueda seguir.
function explicar(err) {
  const m = String(err && err.message);
  if (/bad auth|Authentication failed/i.test(m)) return 'Usuario o contraseña incorrectos: revisa MONGODB_CONTRASENA y que ese usuario tenga la misma contraseña en este proyecto de Atlas.';
  if (/ENOTFOUND|querySrv|ENODATA/i.test(m)) return 'No se encontró el clúster: revisa su dirección (MONGODB_HOST) en .env.';
  if (/Server selection timed out|tlsv1 alert|ECONNRESET|ETIMEDOUT/i.test(m)) return 'Atlas no aceptó la conexión: agrega tu IP actual en Network Access de este proyecto.';
  return m.slice(0, 200);
}

async function prepararCluster(db) {
  try {
    // Indices por fecha: permiten leer rapido solo los cambios (diferenciales).
    await db.collection('ventas').createIndex({ fecha: 1 });
    await db.collection('productos').createIndex({ updatedAt: 1 });
    await db.collection('operaciones').createIndex({ fecha: 1 });
    // No puede haber dos productos activos con el mismo codigo de barras.
    await db.collection('productos').createIndex(
      { codigo: 1 },
      { unique: true, partialFilterExpression: { codigo: { $type: 'string' }, deleted: false } }
    );
  } catch (err) {
    // Un usuario sin permiso para crear indices usa los que ya existan.
    // MongoDB responde 13 (Unauthorized); Atlas, 8000 con "not allowed to do action".
    const sinPermiso = err.code === 13 || (err.code === 8000 && /not allowed to do action/i.test(err.message));
    if (!sinPermiso) throw err;
  }

  // Catalogo de sucursales.
  for (const s of SUCURSALES) {
    await db.collection('sucursales').updateOne({ _id: s.id }, { $set: { nombre: s.nombre } }, { upsert: true });
  }

  // Un cluster nuevo arranca con el catalogo base para que sus usuarios puedan vender.
  if ((await db.collection('productos').estimatedDocumentCount()) === 0) {
    const ahora = new Date();
    await db.collection('productos').insertMany(
      CATALOGO_BASE.map(([codigo, nombre, precio, stock]) => ({ codigo, nombre, precio, stock, version: 1, deleted: false, createdAt: ahora, updatedAt: ahora }))
    );
  }
}

async function conectarCluster(c) {
  if (!c.uri || c.estado === 'conectado' || c.estado === 'conectando') return c;
  c.estado = 'conectando';
  let client;
  try {
    client = new MongoClient(c.uri, { serverSelectionTimeoutMS: 10000 });
    await client.connect();
    const db = client.db(config.mongoDb);
    await db.command({ ping: 1 });
    await prepararCluster(db);
    c.client = client;
    c.db = db;
    c.estado = 'conectado';
    c.error = null;
    c.conectadoDesde = new Date();
    console.log(`${c.nombre}: conectado (${c.host}) como "${c.usuario}".`);
  } catch (err) {
    c.estado = 'error';
    c.error = explicar(err);
    if (client) await client.close().catch(() => {});
    console.warn(`${c.nombre}: sin conexión. ${c.error}`);
  }
  return c;
}

let reintentos;
async function conectarMongo() {
  await Promise.all(clusters.map(conectarCluster));
  if (!disponibles().length) {
    throw new Error('ningún clúster de MongoDB aceptó la conexión. ' + (clusters.find((c) => c.error) || {}).error);
  }
  // Los clusters que fallaron se vuelven a intentar cada 30 segundos.
  if (!reintentos) {
    reintentos = setInterval(() => clusters.filter((c) => c.estado === 'error').forEach(conectarCluster), 30000);
    reintentos.unref();
  }
  return clusters;
}

const disponibles = () => clusters.filter((c) => c.estado === 'conectado');
const cluster = (id) => clusters[id - 1];

function coleccion(id, nombre) {
  const c = cluster(id);
  if (!c || c.estado !== 'conectado') throw Object.assign(new Error(`El clúster ${id} no está disponible.`), { status: 503 });
  return c.db.collection(nombre);
}

const ventas = (id = 1) => coleccion(id, 'ventas');
const productos = (id = 1) => coleccion(id, 'productos');
// Bitacora de altas, cambios y bajas del inventario.
const operaciones = (id = 1) => coleccion(id, 'operaciones');

async function cerrarMongo() {
  clearInterval(reintentos);
  reintentos = undefined;
  for (const c of clusters) {
    if (c.client) await c.client.close().catch(() => {});
    c.client = null;
    c.db = null;
    if (c.estado === 'conectado') c.estado = 'desconectado';
  }
}

module.exports = { conectarMongo, clusters, cluster, disponibles, coleccion, ventas, productos, operaciones, cerrarMongo };
