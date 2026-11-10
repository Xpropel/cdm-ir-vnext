/** Visibility snapshot only — no deny / allow mask.
 * 2026-08-22: user decision removed LLM tool restrictions. This row still
 * writes the agent-visible catalog after factory remounts so live checks
 * can read `drawing-tools-visible.json`.
 *
 * `tools.schemas()` with no argument is the host/global view (CAD + run_code).
 * Native remounts live on the agent plane; pass the standing scope or the
 * session agent so the snapshot matches what the model actually sees.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { restrictAllowList, sanitizeToolName } from '../../plugins/cad-tools/src/catalog.ts'

export const name = 'cdm-visible-tools'
export const inject = ['tools']

const PLUGIN_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = join(PLUGIN_DIR, '..', '..', '..', '..')

function runtimeRoot(): string {
  return process.env.CADH_RUNTIME_DIR || process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
}

/** Wire names of the frozen CAD tools; older freeze files only carry dotted `registered`. */
function readFrozenNames(): string[] {
  const path = join(runtimeRoot(), 'cad-tools-frozen.json')
  if (!existsSync(path)) return []
  try {
    const parsed = JSON.parse(readFileSync(path, 'utf8')) as { registered?: unknown; wireNames?: unknown }
    if (parsed.wireNames && typeof parsed.wireNames === 'object' && !Array.isArray(parsed.wireNames)) {
      return Object.keys(parsed.wireNames).filter((item) => item !== '')
    }
    if (!Array.isArray(parsed.registered)) return []
    return parsed.registered
      .filter((item): item is string => typeof item === 'string' && item !== '')
      .map(sanitizeToolName)
  } catch {
    return []
  }
}

function schemaNames(tools: { schemas?: (scope?: unknown) => unknown }, scope?: unknown): string[] {
  if (typeof tools.schemas !== 'function') return []
  try {
    const rows = scope === undefined ? tools.schemas() : tools.schemas(scope)
    if (!Array.isArray(rows)) return []
    return rows
      .map((row) => (row && typeof row === 'object' && 'name' in row ? String((row as { name: unknown }).name) : ''))
      .filter((name) => name !== '')
      .sort((left, right) => left.localeCompare(right))
  } catch {
    return []
  }
}

function writeSnapshot(
  tools: { schemas?: (scope?: unknown) => unknown },
  preset: string,
  scope: unknown,
  via: string,
): void {
  const intended = restrictAllowList(readFrozenNames(), preset)
  const visible = schemaNames(tools, scope)
  const runtimeDir = runtimeRoot()
  mkdirSync(runtimeDir, { recursive: true })
  const payload = {
    preset,
    mode: 'unrestricted',
    via,
    intended,
    intendedCount: intended.length,
    visible,
    visibleCount: visible.length,
    intendedNotVisible: intended.filter((name) => !visible.includes(name)),
    deny: [],
    allowMask: false,
  }
  writeFileSync(join(runtimeDir, 'drawing-tools-allow.json'), `${JSON.stringify({
    preset,
    mode: 'unrestricted',
    allow: intended,
    count: intended.length,
  }, null, 2)}\n`)
  writeFileSync(join(runtimeDir, 'drawing-tools-visible.json'), `${JSON.stringify(payload, null, 2)}\n`)
}

export async function apply(
  ctx: {
    agent?: unknown
    tools: {
      schemas?: (scope?: unknown) => unknown
    }
    on?: (event: string, listener: (payload: { agent?: unknown }) => void) => void
  },
  config: { preset?: string } = {},
): Promise<void> {
  const preset = typeof config.preset === 'string' && config.preset !== '' ? config.preset : 'drawing'
  let standing: unknown
  try {
    const { scopeOf } = await import('@deepseek-ai/dsh-scope')
    standing = scopeOf(ctx)
  } catch {
    standing = ctx.agent
  }
  writeSnapshot(ctx.tools, preset, standing, standing === undefined ? 'host-fallback' : 'standing-scope')
  if (typeof ctx.on === 'function') {
    ctx.on('agent/session-start', (payload) => {
      if (payload?.agent !== undefined) {
        writeSnapshot(ctx.tools, preset, payload.agent, 'session-agent')
      }
    })
  }
}
