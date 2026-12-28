// Keep the benchmark out of the packaged Explorer and leave frontend/dist intact.
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { build, preview } from 'vite'

const outDir = mkdtempSync(join(tmpdir(), 'explorer-graph-'))
process.on('exit', () => rmSync(outDir, { recursive: true, force: true }))
process.once('SIGINT', () => process.exit(130))
process.once('SIGTERM', () => process.exit(143))
await build({ build: { outDir, emptyOutDir: true, rollupOptions: { input: 'benchmarks/graph.html' } } })
const server = await preview({ build: { outDir }, preview: { host: '127.0.0.1', port: 4174, strictPort: true } })
console.log('Graph benchmark at ' + server.resolvedUrls.local[0] + 'benchmarks/graph.html')
