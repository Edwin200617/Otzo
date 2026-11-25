// Cajas: registran cada venta en MongoDB al momento, en el cluster que el
// enrutador asigno al cliente (req.cluster).
const express = require('express');
const { ObjectId } = require('mongodb');
const { ventas, productos } = require('../db/mongo');
const { SUCURSALES, CAJAS_POR_SUCURSAL } = require('../sucursales');
const v = require('../validacion');
const d = require('../descripciones');

const router = express.Router();
const MAX_RENGLONES = 50;

function aRespuesta(doc) {
  return {
    id: doc._id.toString(),
    folio: doc._id.toString().slice(-8).toUpperCase(),
    sucursalId: doc.sucursalId,
    sucursal: doc.sucursalNombre,
    caja: doc.caja,
    cajero: doc.cajero,
    articulos: doc.items.reduce((n, i) => n + i.cantidad, 0),
    items: doc.items,
    total: doc.total,
    metodoPago: doc.metodoPago,
    recibido: doc.recibido,
    cambio: doc.cambio,
    fecha: doc.fecha,
  };
}

// Ultimas ventas (en vivo, desde MongoDB).
router.get('/', async (req, res) => {
  const docs = await ventas(req.cluster).find().sort({ fecha: -1 }).limit(15).toArray();
  res.json(docs.map(aRespuesta));
});

// Registrar una venta.
router.post('/', async (req, res) => {
  const b = req.body || {};
  const campos = {};

  const sucursal = SUCURSALES.find((s) => s.id === b.sucursalId);
  if (!sucursal) campos.sucursalId = 'Elige una sucursal.';

  const caja = v.entero(b.caja, 1, CAJAS_POR_SUCURSAL);
  if (caja === null) campos.caja = 'Elige una caja.';

  const cajero = v.soloLetras(b.cajero, 3, 40);
  if (!cajero) campos.cajero = 'Escribe el nombre del cajero: solo letras, de 3 a 40 caracteres.';

  const metodoPago = ['efectivo', 'tarjeta'].includes(b.metodoPago) ? b.metodoPago : null;
  if (!metodoPago) campos.metodoPago = 'Elige el método de pago.';

  let telefono = null;
  if (b.telefono !== undefined && b.telefono !== null && b.telefono !== '') {
    telefono = v.digitosExactos(b.telefono, 10);
    if (!telefono) campos.telefono = 'El teléfono debe tener exactamente 10 dígitos.';
  }

  // Renglones del ticket: producto y cantidad. El precio NO se toma del
  // cliente; se lee de la base de datos.
  const renglones = [];
  if (!Array.isArray(b.items) || b.items.length < 1 || b.items.length > MAX_RENGLONES) {
    campos.items = `El ticket debe tener de 1 a ${MAX_RENGLONES} productos.`;
  } else {
    const vistos = new Set();
    for (const it of b.items) {
      const id = it && it.productoId;
      const cantidad = v.entero(it && it.cantidad, 1, 99);
      if (typeof id !== 'string' || !/^[0-9a-f]{24}$/.test(id) || cantidad === null || vistos.has(id)) {
        campos.items = 'Hay un producto inválido en el ticket (la cantidad debe ser un entero de 1 a 99).';
        break;
      }
      vistos.add(id);
      renglones.push({ _id: new ObjectId(id), cantidad });
    }
  }

  if (Object.keys(campos).length) return res.status(400).json({ error: 'Revisa los datos marcados.', campos });

  const docs = await productos(req.cluster).find({ _id: { $in: renglones.map((r) => r._id) }, deleted: { $ne: true } }).toArray();
  const porId = new Map(docs.map((d) => [d._id.toString(), d]));
  if (porId.size !== renglones.length) {
    return res.status(409).json({ error: 'Un producto del ticket ya no existe. Quítalo e intenta de nuevo.' });
  }

  let totalCentavos = 0;
  const items = renglones.map((r) => {
    const p = porId.get(r._id.toString());
    const precioCentavos = Math.round(p.precio * 100);
    const importe = precioCentavos * r.cantidad;
    totalCentavos += importe;
    return { productoId: r._id.toString(), codigo: p.codigo || '', nombre: p.nombre, precio: precioCentavos / 100, cantidad: r.cantidad, importe: importe / 100 };
  });

  let recibidoCentavos = totalCentavos;
  if (metodoPago === 'efectivo') {
    recibidoCentavos = v.centavos(b.recibido, 6);
    if (recibidoCentavos === null) {
      return res.status(400).json({ error: 'Revisa los datos marcados.', campos: { recibido: 'Escribe cuánto efectivo recibiste (solo números, máximo 2 decimales).' } });
    }
    if (recibidoCentavos < totalCentavos) {
      return res.status(400).json({ error: 'Revisa los datos marcados.', campos: { recibido: 'El efectivo recibido no alcanza para cubrir el total.' } });
    }
  }

  // Descuenta el stock. Cada descuento es atomico y solo ocurre si alcanza
  // (stock >= cantidad), asi dos cajas no pueden vender la misma ultima pieza.
  // El _id de la venta se crea desde ahora para anotar su folio en cada producto.
  const ahora = new Date();
  const ventaId = new ObjectId();
  const descontados = [];
  for (const r of renglones) {
    const resultado = await productos(req.cluster).findOneAndUpdate(
      { _id: r._id, deleted: { $ne: true }, stock: { $gte: r.cantidad } },
      [{ $set: {
        stock: { $subtract: ['$stock', r.cantidad] }, version: { $add: ['$version', 1] },
        updatedAt: ahora, actualizadoLocal: d.fechaLocal(ahora), actualizadoPor: req.cliente,
        // La existencia de antes se lee del propio documento, al momento de descontar.
        ultimoCambio: { $concat: [`Venta ${d.folio(ventaId)}: ${d.vendidas(r.cantidad)}, existencia de `, { $toString: '$stock' }, ' a ', { $toString: { $subtract: ['$stock', r.cantidad] } }, ' piezas'] },
      } }],
      { returnDocument: 'after', projection: { stock: 1 } }
    );
    if (!resultado) {
      // No alcanzo: se devuelve lo ya descontado y se cancela la venta.
      for (const x of descontados) {
        const momento = new Date();
        await productos(req.cluster).updateOne({ _id: x._id }, {
          $inc: { stock: x.cantidad, version: 1 },
          $set: { updatedAt: momento, actualizadoLocal: d.fechaLocal(momento), actualizadoPor: req.cliente, ultimoCambio: d.ultimo.devolucion(x.cantidad) },
        });
      }
      const actual = await productos(req.cluster).findOne({ _id: r._id, deleted: { $ne: true } });
      const nombre = porId.get(r._id.toString()).nombre;
      return res.status(409).json({
        error: actual
          ? `No hay suficiente stock de "${nombre}": quedan ${actual.stock}.`
          : `"${nombre}" ya no existe. Quítalo del ticket e intenta de nuevo.`,
      });
    }
    descontados.push(r);
  }

  const venta = {
    sucursalId: sucursal.id,
    sucursalNombre: sucursal.nombre,
    caja,
    cajero,
    items,
    total: totalCentavos / 100,
    metodoPago,
    recibido: recibidoCentavos / 100,
    cambio: (recibidoCentavos - totalCentavos) / 100,
    telefonoCliente: telefono,
    cliente: req.cliente, // quien la registro (encabezado X-Cliente)
    fecha: ahora,
    fechaLocal: d.fechaLocal(ahora), // la misma fecha, en hora local, para leerla en Atlas
  };
  venta.descripcion = d.venta(venta);
  await ventas(req.cluster).insertOne({ _id: ventaId, ...venta });
  res.status(201).json(aRespuesta({ _id: ventaId, ...venta }));
});

module.exports = router;
