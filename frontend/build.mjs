// Publish only browser assets. The Python API stays on Render.
import { copyFile, mkdir } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(fileURLToPath(import.meta.url));
const files = [
  ['apply/index.html', 'apply/index.html'],
  ['apply/apply.css', 'apply/apply.css'],
  ['apply/apply.js', 'apply/apply.js'],
  ['manager/index.html', 'manager/index.html'],
  ['manager/manager.css', 'manager/manager.css'],
  ['manager/manager.js', 'manager/manager.js'],
  ['shared/base.css', 'assets/base.css'],
];

for (const [source, target] of files) {
  const destination = join(root, 'dist', target);
  await mkdir(dirname(destination), { recursive: true });
  await copyFile(join(root, source), destination);
}
console.log(`Built ${files.length} frontend assets in frontend/dist.`);
