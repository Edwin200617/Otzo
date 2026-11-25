// Carga el catalogo base en los clusters de MongoDB conectados: npm run datos-demo
// No toca los productos que ya existan con el mismo codigo.
const { conectarMongo, disponibles, productos, cerrarMongo } = require('./db/mongo');
const CATALOGO_BASE = require('./catalogoBase');

(async () => {
  try {
    await conectarMongo();
    for (const c of disponibles()) {
      let nuevos = 0;
      for (const [codigo, nombre, precio, stock] of CATALOGO_BASE) {
        if (await productos(c.id).findOne({ codigo, deleted: false })) continue;
        const ahora = new Date();
        await productos(c.id).insertOne({ codigo, nombre, precio, stock, version: 1, deleted: false, createdAt: ahora, updatedAt: ahora });
        nuevos++;
      }
      console.log(`${c.nombre}: productos agregados ${nuevos} (ya existian ${CATALOGO_BASE.length - nuevos}).`);
    }
  } catch (err) {
    console.error('No se pudieron cargar los datos:', err.message);
    process.exitCode = 1;
  } finally {
    await cerrarMongo();
  }
})();
