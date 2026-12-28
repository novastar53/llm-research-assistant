// Run after 'npm run build -- --manifest' in frontend/. Pass a dist directory
// as the first argument to compare production builds from different revisions.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { gzipSync } from 'node:zlib'

const dist = process.argv[2] ?? fileURLToPath(new URL('../../frontend/dist/', import.meta.url))
const manifest = JSON.parse(readFileSync(join(dist, '.vite/manifest.json'), 'utf8'))
const files = new Set()
function visit(key) {
  const chunk = manifest[key]
  if (files.has(chunk.file)) return
  files.add(chunk.file)
  for (const css of chunk.css ?? []) files.add(css)
  // Dynamic imports are requested by interactions, outside the startup budget.
  for (const dependency of chunk.imports ?? []) visit(dependency)
}
visit('index.html')
const result = {}
for (const extension of ['js', 'css']) {
  const assets = [...files].filter(file => file.endsWith('.' + extension))
  const buffers = assets.map(file => readFileSync(join(dist, file)))
  result[extension] = {
    assets,
    bytes: buffers.reduce((n, data) => n + data.length, 0),
    gzip_bytes: buffers.reduce((n, data) => n + gzipSync(data).length, 0),
  }
}
console.log(JSON.stringify(result, null, 2))
