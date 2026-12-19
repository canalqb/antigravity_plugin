// Helper: criptografa/descriptografa valores com o cryptoStore do antigravity-add-model.
// Uso: node addon_crypto.js <addonPath> <dataDir> < encrypt|decrypt < {"values":[...]}
// Le e escreve JSON por stdin/stdout; nunca imprime argumentos ou segredos em log.
const path = require('path');

async function main() {
  const addonPath = process.argv[2];
  const dataDir = process.argv[3];
  const op = process.argv[4];
  if (!addonPath || !dataDir || !['encrypt', 'decrypt'].includes(op)) {
    process.stderr.write('uso: node addon_crypto.js <addonPath> <dataDir> <encrypt|decrypt>\n');
    process.exit(2);
  }
  const cs = require(path.join(addonPath, 'dist', 'cryptoStore.js'));
  cs.configureCredentialDirectory(dataDir);
  let raw = '';
  process.stdin.setEncoding('utf8');
  for await (const chunk of process.stdin) raw += chunk;
  let request;
  try {
    request = JSON.parse(raw || '{}');
  } catch (e) {
    process.stderr.write('JSON de entrada invalido\n');
    process.exit(3);
  }
  const values = Array.isArray(request.values) ? request.values : [];
  const out = values.map((v) => {
    try {
      if (typeof v !== 'string' || v === '') return '';
      if (op === 'decrypt') return cs.decryptString(v);
      if (v.startsWith('local-gcm:') || v.startsWith('enc:')) return v;
      return cs.encryptString(v);
    } catch (e) {
      return '';
    }
  });
  process.stdout.write(JSON.stringify({ values: out }));
}

main().catch((e) => {
  process.stderr.write(String(e && e.message ? e.message : e) + '\n');
  process.exit(1);
});
