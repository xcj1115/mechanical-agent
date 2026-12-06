import { cp, copyFile, mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const home = fileURLToPath(new URL('../', import.meta.url));
const source = path.join(home, 'node_modules', 'pdfjs-dist');
const target = path.join(home, 'renderer', 'vendor');
await mkdir(target, { recursive: true });
await Promise.all([
  ...['pdf.mjs', 'pdf.worker.mjs'].map(name => copyFile(path.join(source, 'build', name), path.join(target, name))),
  ...['cmaps', 'standard_fonts'].map(name => cp(path.join(source, name), path.join(target, name), { recursive: true })),
  copyFile(path.join(source, 'LICENSE'), path.join(target, 'PDFJS-LICENSE.txt'))
]);
