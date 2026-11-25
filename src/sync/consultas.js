// Consultas de la sincronizacion para el dashboard (solo leen):
//
//   GET /sincronizacion/pendientes   cada movimiento que falta por copiar, con el
//                                    cliente (bot) que lo hizo y su cluster
//   GET /sincronizacion/historial    las corridas del ETL agrupadas por hora
//   GET /transformacion/ejemplo      una venta real: su documento en MongoDB y
//                                    las filas en que quedo en PostgreSQL
const { ObjectId } = require('mongodb');
const config = require('../config');
const mongo = require('../db/mongo');
const { pool } = require('../db/postgres');
const { leerMarcas, pendientes } = require('./syncService');

const LIMITE = 400; // documentos de cada tipo que se detallan por cluster
const OPERACION = { CREAR: 'INSERT', ACTUALIZAR: 'UPDATE', ELIMINAR: 'DELETE' };
const VERBO = { CREAR: 'Alta de producto', ACTUALIZAR: 'Cambio de producto', ELIMINAR: 'Baja de producto' };
const folio = (id) => String(id).slice(-8).toUpperCase();
const dinero = (n) => '$' + Number(n || 0).toLocaleString('es-MX', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

// ---------- Pendientes, movimiento por movimiento ----------
async function pendientesDeCluster(c, desde) {
  const [docsVentas, docsOps, docsProd] = await Promise.all([
    mongo.ventas(c.id).find({ fecha: { $gt: desde } }).sort({ fecha: -1 }).limit(LIMITE).toArray(),
    mongo.operaciones(c.id).find({ fecha: { $gt: desde } }).sort({ fecha: -1 }).limit(LIMITE).toArray(),
    mongo.productos(c.id).find({ updatedAt: { $gt: desde } }).sort({ updatedAt: -1 }).limit(LIMITE).toArray(),
  ]);

  // Nombre de los productos que aparecen en las operaciones.
  const porId = new Map(docsProd.map((p) => [String(p._id), p]));
  const faltan = [...new Set(docsOps.map((o) => String(o.productoId)))].filter((id) => !porId.has(id) && ObjectId.isValid(id));
  if (faltan.length) {
    const extra = await mongo.productos(c.id)
      .find({ _id: { $in: faltan.map((id) => new ObjectId(id)) } }, { projection: { nombre: 1, codigo: 1 } })
      .toArray();
    for (const p of extra) porId.set(String(p._id), p);
  }

  // Ultimo movimiento pendiente que toco cada producto: dice que bot lo cambio.
  const ultimo = new Map();
  const anotar = (productoId, mov) => {
    const id = String(productoId);
    const previo = ultimo.get(id);
    if (!previo || mov.fecha > previo.fecha) ultimo.set(id, mov);
  };

  const movimientos = [];
  for (const v of docsVentas) {
    const articulos = (v.items || []).reduce((t, it) => t + (it.cantidad || 0), 0);
    const mov = {
      documento: 'venta', operacion: 'INSERT', id: String(v._id), cluster: c.id,
      cliente: v.cliente || 'anonimo', fecha: v.fecha,
      texto: `Venta ${folio(v._id)}: ${dinero(v.total)} en ${v.sucursalNombre || v.sucursalId}, caja ${v.caja} (${articulos} artículo${articulos === 1 ? '' : 's'})`,
    };
    movimientos.push(mov);
    for (const it of v.items || []) anotar(it.productoId, mov);
  }
  for (const o of docsOps) {
    const p = porId.get(String(o.productoId));
    const mov = {
      documento: 'operacion', operacion: OPERACION[o.tipo] || o.tipo, id: String(o._id), cluster: c.id,
      cliente: o.cliente || 'anonimo', fecha: o.fecha,
      texto: o.descripcion || `${VERBO[o.tipo] || o.tipo}: ${p ? p.nombre : 'producto …' + String(o.productoId).slice(-6)}${p && p.codigo ? ` (${p.codigo})` : ''}`,
    };
    movimientos.push(mov);
    anotar(o.productoId, mov);
  }
  const productos = docsProd.map((p) => {
    const mov = ultimo.get(String(p._id));
    return {
      documento: 'producto', operacion: p.deleted === true ? 'DELETE' : p.version > 1 ? 'UPDATE' : 'INSERT',
      id: String(p._id), cluster: c.id, cliente: mov ? mov.cliente : (p.actualizadoPor || null), fecha: p.updatedAt,
      texto: `${p.nombre}${p.codigo ? ` (${p.codigo})` : ''}: ${dinero(p.precio)}, stock ${p.stock}, versión ${p.version}${p.deleted === true ? ', dado de baja' : ''}`,
      motivo: p.ultimoCambio || (mov ? (mov.documento === 'venta' ? `Stock descontado por la venta ${folio(mov.id)}` : mov.texto.split(':')[0]) : null),
    };
  });
  return { movimientos, productos };
}

async function pendientesDetalle() {
  const [cuenta, marcas] = await Promise.all([pendientes(), leerMarcas()]);
  const partes = await Promise.all(mongo.disponibles().map((c) => pendientesDeCluster(c, marcas.get(c.id) || new Date(0))));
  const porFecha = (a, b) => new Date(b.fecha) - new Date(a.fecha);
  const movimientos = partes.flatMap((p) => p.movimientos).sort(porFecha);
  const productos = partes.flatMap((p) => p.productos).sort(porFecha);
  return {
    generado: new Date(),
    ...cuenta,
    movimientos,
    productosPendientes: productos,
    detallados: movimientos.length + productos.length,
    limitePorCluster: LIMITE,
  };
}

// ---------- Historial de corridas, agrupado por hora ----------
async function historialPorHora(horas) {
  const h = Math.min(Math.max(parseInt(horas, 10) || 24, 1), 24 * 31);
  const { rows } = await pool.query(
    `SELECT id, inicio, fin, ventas, productos, operaciones, resultado, error, detalle, origen,
            to_char(inicio AT TIME ZONE $1, 'YYYY-MM-DD') AS dia,
            extract(hour FROM inicio AT TIME ZONE $1)::int AS hora
     FROM historial_sincronizacion
     WHERE inicio >= now() - make_interval(hours => $2::int)
     ORDER BY inicio DESC
     LIMIT 3000`,
    [config.syncZona, h]
  );
  const grupos = [];
  for (const r of rows) {
    let g = grupos[grupos.length - 1];
    if (!g || g.dia !== r.dia || g.hora !== r.hora) {
      g = { dia: r.dia, hora: r.hora, corridas: 0, conDatos: 0, errores: 0, automaticas: 0, manuales: 0, ventas: 0, productos: 0, operaciones: 0, lista: [] };
      grupos.push(g);
    }
    const copiados = r.ventas + r.productos + r.operaciones;
    g.corridas++;
    if (copiados) g.conDatos++;
    if (r.resultado !== 'OK') g.errores++;
    if (r.origen === 'automatica') g.automaticas++;
    if (r.origen === 'manual') g.manuales++;
    g.ventas += r.ventas;
    g.productos += r.productos;
    g.operaciones += r.operaciones;
    g.lista.push({
      id: r.id, inicio: r.inicio, fin: r.fin, duracionMs: new Date(r.fin) - new Date(r.inicio), origen: r.origen,
      ventas: r.ventas, productos: r.productos, operaciones: r.operaciones, resultado: r.resultado, error: r.error,
      clusters: Array.isArray(r.detalle) ? r.detalle.map((d) => ({ cluster: d.cluster, resultado: d.resultado, ventas: d.ventas || 0, productos: d.productos || 0, operaciones: d.operaciones || 0, error: d.error || null })) : [],
    });
  }
  return { zona: config.syncZona, horas: h, corridas: rows.length, grupos };
}

// ---------- Un ejemplo real de la transformacion ----------
// Busca una venta ya copiada (de preferencia con cliente y 2 articulos) y
// devuelve su documento de MongoDB junto con las filas que genero en PostgreSQL.
async function ejemploTransformacion(n) {
  const salto = Math.min(Math.max(parseInt(n, 10) || 0, 0), 5000);
  const buscar = (filtro) => pool.query(
    `SELECT v.id, v.cluster_id FROM ventas v ${filtro} ORDER BY v.fecha DESC LIMIT 15 OFFSET $1`, [salto]);
  const conRenglones = (cuantos) => `WHERE v.cliente_id IS NOT NULL AND (SELECT count(*) FROM venta_detalle d WHERE d.venta_id = v.id) ${cuantos}`;
  let candidatas = (await buscar(conRenglones('= 2'))).rows;
  if (!candidatas.length) candidatas = (await buscar(conRenglones('BETWEEN 1 AND 4'))).rows;
  if (!candidatas.length) candidatas = (await buscar('')).rows;

  for (const f of candidatas) {
    const c = mongo.cluster(f.cluster_id);
    if (!c || c.estado !== 'conectado' || !ObjectId.isValid(f.id)) continue;
    const documento = await mongo.ventas(f.cluster_id).findOne({ _id: new ObjectId(f.id) });
    if (!documento) continue;
    const [venta, detalle] = await Promise.all([
      pool.query(
        `SELECT id, cluster_id, sucursal_id, cliente_id, caja, cajero, total::float8 AS total, metodo_pago, fecha, sincronizado_en
         FROM ventas WHERE id = $1`, [f.id]),
      pool.query(
        `SELECT venta_id, renglon, producto_id, codigo, nombre, precio::float8 AS precio, cantidad, importe::float8 AS importe
         FROM venta_detalle WHERE venta_id = $1 ORDER BY renglon`, [f.id]),
    ]);
    const fila = venta.rows[0];
    if (!fila) continue;
    const cliente = fila.cliente_id
      ? (await pool.query('SELECT id, telefono, registrado_en FROM clientes WHERE id = $1', [fila.cliente_id])).rows[0] || null
      : null;
    return {
      n: salto,
      cluster: f.cluster_id,
      clusterNombre: c.nombre,
      documento,
      tablas: { clientes: cliente, ventas: fila, venta_detalle: detalle.rows },
    };
  }
  return null;
}

// ---------- Movimientos: que registro quedo en que cluster ----------
// Lista los documentos mas recientes de los tres clusters (o de uno), con su _id
// completo para buscarlo en Atlas, el bot que lo hizo y si ya esta en PostgreSQL.
// `q` busca por _id exacto, por folio (ultimos 8 caracteres), por bot o por texto.
const escapar = (t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
// Textos de la pestana Movimientos: una linea principal y un detalle debajo.
const piezas = (n) => `${n} pieza${n === 1 ? '' : 's'}`;
function filaVenta(v, c, marca) {
  const n = (v.items || []).reduce((t, it) => t + (it.cantidad || 0), 0);
  const pago = v.metodoPago === 'tarjeta' ? 'con tarjeta' : 'en efectivo';
  return {
    coleccion: 'ventas', documento: 'venta', operacion: 'INSERT', id: String(v._id), cluster: c.id, cliente: v.cliente || 'anonimo', fecha: v.fecha,
    texto: `Venta ${folio(v._id)} de ${dinero(v.total)} en ${v.sucursalNombre || v.sucursalId}, caja ${v.caja}, cobrada ${pago} (${n} artículo${n === 1 ? '' : 's'})`,
    detalle: 'Se vendió: ' + (v.items || []).map((it) => `${it.cantidad} × ${it.nombre} (${dinero(it.importe)})`).join(', '),
    sincronizado: v.fecha <= marca,
  };
}
function filaProducto(p, c, marca) {
  const estado = p.deleted === true ? 'dado de baja' : `${dinero(p.precio)}, ${piezas(p.stock)} en existencia`;
  return {
    coleccion: 'productos', documento: 'producto', operacion: p.deleted === true ? 'DELETE' : p.version > 1 ? 'UPDATE' : 'INSERT',
    id: String(p._id), cluster: c.id, cliente: p.actualizadoPor || null, fecha: p.updatedAt,
    texto: `Producto ${p.nombre}${p.codigo ? ` (${p.codigo})` : ''}: ${estado}`,
    detalle: `Último cambio: ${p.ultimoCambio || 'sin registro'}. Versión ${p.version}.`,
    sincronizado: p.updatedAt <= marca,
  };
}

const POR_PAGINA = 20;
async function movimientos({ cluster, tipo, q, pagina } = {}) {
  const pag = Math.min(Math.max(parseInt(pagina, 10) || 1, 1), 200);
  const lim = pag * POR_PAGINA; // de cada coleccion basta traer hasta el final de esta pagina
  const tipos = ['venta', 'operacion', 'producto'].includes(tipo) ? [tipo] : ['venta', 'operacion', 'producto'];
  const marcas = await leerMarcas();
  const numCluster = Number(cluster) || 0; // 0 = los tres
  const lista = mongo.disponibles().filter((c) => !numCluster || c.id === numCluster);
  const texto = String(q || '').trim().slice(0, 60);
  const esId = /^[0-9a-f]{24}$/i.test(texto);
  const esFolio = /^[0-9a-f]{8}$/i.test(texto);
  const re = texto && !esId ? new RegExp(escapar(texto), 'i') : null;

  const porCluster = await Promise.all(lista.map(async (c) => {
    const marca = marcas.get(c.id) || new Date(0);
    const filtro = (campos) => {
      if (esId) return { _id: new ObjectId(texto) };
      if (!re) return {};
      const o = campos.map((k) => ({ [k]: re }));
      if (esFolio) o.push({ $expr: { $regexMatch: { input: { $toString: '$_id' }, regex: texto + '$', options: 'i' } } });
      return { $or: o };
    };
    const filas = [];
    let total = 0;
    if (tipos.includes('venta')) {
      const f = filtro(['cliente', 'cajero', 'sucursalNombre', 'items.nombre', 'telefonoCliente']);
      const [docs, n] = await Promise.all([mongo.ventas(c.id).find(f).sort({ fecha: -1 }).limit(lim).toArray(), mongo.ventas(c.id).countDocuments(f)]);
      total += n;
      for (const v of docs) filas.push(filaVenta(v, c, marca));
    }
    if (tipos.includes('operacion')) {
      const f = filtro(['cliente', 'tipo', 'descripcion']);
      const [docs, n] = await Promise.all([mongo.operaciones(c.id).find(f).sort({ fecha: -1 }).limit(lim).toArray(), mongo.operaciones(c.id).countDocuments(f)]);
      total += n;
      const ids = [...new Set(docs.map((o) => String(o.productoId)))].filter((x) => ObjectId.isValid(x)).map((x) => new ObjectId(x));
      const nombres = new Map((ids.length ? await mongo.productos(c.id).find({ _id: { $in: ids } }, { projection: { nombre: 1, codigo: 1 } }).toArray() : []).map((p) => [String(p._id), p]));
      for (const o of docs) {
        const p = nombres.get(String(o.productoId));
        filas.push({ coleccion: 'operaciones', documento: 'operacion', operacion: OPERACION[o.tipo] || o.tipo, id: String(o._id), cluster: c.id, cliente: o.cliente || 'anonimo', fecha: o.fecha,
          texto: o.descripcion || `${VERBO[o.tipo] || o.tipo}: ${p ? p.nombre : 'producto …' + String(o.productoId).slice(-6)}${p && p.codigo ? ` (${p.codigo})` : ''}`,
          sincronizado: o.fecha <= marca });
      }
    }
    if (tipos.includes('producto')) {
      const f = filtro(['nombre', 'codigo', 'actualizadoPor', 'ultimoCambio']);
      const [docs, n] = await Promise.all([mongo.productos(c.id).find(f).sort({ updatedAt: -1 }).limit(lim).toArray(), mongo.productos(c.id).countDocuments(f)]);
      total += n;
      for (const p of docs) filas.push(filaProducto(p, c, marca));
    }
    return { filas, total };
  }));

  // Se juntan los tres clusters, se ordenan por fecha y se corta la pagina pedida.
  const total = porCluster.reduce((t, x) => t + x.total, 0);
  const paginas = Math.max(1, Math.ceil(total / POR_PAGINA));
  const actual = Math.min(pag, paginas); // si pidio una pagina que ya no existe, la ultima
  const filas = porCluster.flatMap((x) => x.filas).sort((a, b) => new Date(b.fecha) - new Date(a.fecha)).slice((actual - 1) * POR_PAGINA, actual * POR_PAGINA);
  const totales = await Promise.all(mongo.disponibles().map(async (c) => ({
    cluster: c.id,
    ventas: await mongo.ventas(c.id).estimatedDocumentCount(),
    operaciones: await mongo.operaciones(c.id).estimatedDocumentCount(),
    productos: await mongo.productos(c.id).estimatedDocumentCount(),
  })));
  return {
    generado: new Date(), filtro: { cluster: numCluster, tipo: tipos.length === 1 ? tipos[0] : 'todo', q: texto },
    pagina: actual, paginas, porPagina: POR_PAGINA, total, totales, filas,
  };
}

module.exports = { pendientesDetalle, historialPorHora, ejemploTransformacion, movimientos };
