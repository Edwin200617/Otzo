// Inventario: operaciones CRUD de productos sobre MongoDB.
// Cada peticion trabaja en el cluster que el enrutador asigno al cliente (req.cluster).
//
// Manejo de concurrencia: cada producto tiene un numero de "version".
// Para modificar o borrar, el cliente envia la version que tenia en pantalla.
// Si otro usuario (o una venta) ya cambio el producto, la version no coincide
// y el servidor responde 409 (conflicto) en lugar de pisar ese cambio.
const express = require('express');
const { ObjectId } = require('mongodb');
const { productos, operaciones } = require('../db/mongo');
const v = require('../validacion');
const d = require('../descripciones');

const router = express.Router();

function aRespuesta(doc) {
  return {
    id: doc._id.toString(),
    codigo: doc.codigo || '',
    nombre: doc.nombre,
    precio: doc.precio,
    stock: doc.stock,
    version: doc.version,
    updatedAt: doc.updatedAt,
  };
}

const idValido = (id) => typeof id === 'string' && /^[0-9a-f]{24}$/.test(id);

// Revisa todos los campos. Devuelve { datos } o { campos } con el error de cada campo.
function validar(body) {
  const b = body || {};
  const campos = {};

  const codigo = v.digitosExactos(b.codigo, 13);
  if (!codigo) campos.codigo = 'El código de barras debe tener exactamente 13 dígitos.';

  const nombre = v.nombreProducto(b.nombre, 2, 60);
  if (!nombre) campos.nombre = 'El nombre debe tener de 2 a 60 caracteres (letras, números y . , - / %).';

  const precio = v.centavos(b.precio, 5);
  if (precio === null || precio < 1) campos.precio = 'El precio debe ser un número mayor a 0, máximo 99999.99.';

  const stock = v.entero(b.stock, 0, 99999);
  if (stock === null) campos.stock = 'El stock debe ser un número entero de 0 a 99999.';

  if (Object.keys(campos).length) return { campos };
  return { datos: { codigo, nombre, precio: precio / 100, stock } };
}

const errorCampos = (res, campos) => res.status(400).json({ error: 'Revisa los datos marcados.', campos });
const codigoRepetido = (res) =>
  res.status(409).json({ error: 'Ya existe un producto con ese código de barras.', campos: { codigo: 'Este código ya está registrado.' } });

// Quien hizo la peticion (encabezado X-Cliente, por ejemplo bot-3).
const quien = (req) => String(req.cliente || req.get('X-Cliente') || 'anonimo').slice(0, 100);

// Cada cambio al catalogo deja un documento en operaciones, con lo que se hizo
// escrito en palabras y la hora local, para leerlo directo en Atlas.
async function registrar(tipo, productoId, req, descripcion) {
  const fecha = new Date();
  await operaciones(req.cluster).insertOne({
    tipo,
    descripcion,
    productoId: productoId.toString(),
    cliente: quien(req),
    fecha,
    fechaLocal: d.fechaLocal(fecha),
  });
}

// Cuando una escritura con version no encuentra nada: o no existe (404)
// o alguien mas lo cambio antes (409).
async function responderConflicto(req, res, _id) {
  const actual = await productos(req.cluster).findOne({ _id, deleted: { $ne: true } });
  if (!actual) return res.status(404).json({ error: 'El producto ya no existe.' });
  return res.status(409).json({
    error: 'El producto cambió mientras lo editabas (otro usuario o una venta). Revisa los datos actuales e intenta de nuevo.',
    actual: aRespuesta(actual),
  });
}

// READ
router.get('/', async (req, res) => {
  const docs = await productos(req.cluster).find({ deleted: { $ne: true } }).sort({ nombre: 1 }).toArray();
  res.json(docs.map(aRespuesta));
});

// CREATE
router.post('/', async (req, res) => {
  const { datos, campos } = validar(req.body);
  if (campos) return errorCampos(res, campos);
  const ahora = new Date();
  const doc = {
    ...datos, version: 1, deleted: false, createdAt: ahora, updatedAt: ahora, creadoLocal: d.fechaLocal(ahora), actualizadoLocal: d.fechaLocal(ahora),
    actualizadoPor: quien(req), ultimoCambio: d.ultimo.alta(datos), // quien lo cambio por ultima vez y que hizo
  };
  try {
    const { insertedId } = await productos(req.cluster).insertOne(doc);
    await registrar('CREAR', insertedId, req, d.alta(doc));
    res.status(201).json(aRespuesta({ _id: insertedId, ...doc }));
  } catch (err) {
    if (err.code === 11000) return codigoRepetido(res);
    throw err;
  }
});

// UPDATE (requiere la version que el cliente tenia)
router.put('/:id', async (req, res) => {
  if (!idValido(req.params.id)) return res.status(404).json({ error: 'El producto ya no existe.' });
  const version = v.entero(req.body && req.body.version, 1, 999999999);
  if (version === null) return res.status(400).json({ error: 'Falta la versión del producto.' });
  const { datos, campos } = validar(req.body);
  if (campos) return errorCampos(res, campos);

  const _id = new ObjectId(req.params.id);
  try {
    // Operacion atomica: solo actualiza si la version sigue siendo la misma.
    // Devuelve el documento de antes, para describir que cambio.
    // El texto del cambio se arma con el documento actual; si otro lo cambio
    // en medio, la version ya no coincide y no se escribe nada.
    const ahora = new Date();
    const previo = await productos(req.cluster).findOne({ _id, version, deleted: { $ne: true } });
    if (!previo) return responderConflicto(req, res, _id);
    const antes = await productos(req.cluster).findOneAndUpdate(
      { _id, version, deleted: { $ne: true } },
      { $set: { ...datos, updatedAt: ahora, actualizadoLocal: d.fechaLocal(ahora), actualizadoPor: quien(req), ultimoCambio: d.ultimo.cambio(previo, { ...previo, ...datos }) }, $inc: { version: 1 } },
      { returnDocument: 'before' }
    );
    if (!antes) return responderConflicto(req, res, _id);
    const actualizado = { ...antes, ...datos, version: antes.version + 1, updatedAt: ahora };
    await registrar('ACTUALIZAR', _id, req, d.cambio(antes, actualizado));
    res.json(aRespuesta(actualizado));
  } catch (err) {
    if (err.code === 11000) return codigoRepetido(res);
    throw err;
  }
});

// DELETE (borrado logico, para que la sincronizacion pueda propagarlo)
router.delete('/:id', async (req, res) => {
  if (!idValido(req.params.id)) return res.status(404).json({ error: 'El producto ya no existe.' });
  const version = v.entero(req.query.version, 1, 999999999);
  if (version === null) return res.status(400).json({ error: 'Falta la versión del producto.' });

  const _id = new ObjectId(req.params.id);
  const borrado = await productos(req.cluster).findOneAndUpdate(
    { _id, version, deleted: { $ne: true } },
    { $set: { deleted: true, updatedAt: new Date(), actualizadoLocal: d.fechaLocal(), actualizadoPor: quien(req), ultimoCambio: d.ultimo.baja() }, $inc: { version: 1 } }
  );
  if (!borrado) return responderConflicto(req, res, _id);
  await registrar('ELIMINAR', _id, req, d.baja(borrado));
  res.status(204).end();
});

module.exports = router;
