// Corre una sincronizacion manual desde la terminal: npm run sync
const { conectarMongo, cerrarMongo } = require('../db/mongo');
const { pool, prepararPostgres } = require('../db/postgres');
const { sincronizar } = require('./syncService');

(async () => {
  try {
    await conectarMongo();
    await prepararPostgres();
    console.log(await sincronizar());
  } catch (err) {
    console.error('Fallo la sincronizacion:', err.message);
    process.exitCode = 1;
  } finally {
    await cerrarMongo();
    await pool.end();
  }
})();
