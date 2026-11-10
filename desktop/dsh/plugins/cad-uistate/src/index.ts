/**
 * @cdm-ir/dsh-cad-uistate — contributes the live canvas selection as dynamic
 * runtime context.
 *
 * It cannot be a static persona section (the selection changes every pick) and
 * it cannot be a `systemPrompt.context()` provider either, because those are
 * resolved synchronously and the state lives behind the Python bridge. The
 * `system-prompt/assemble` waterfall is the asynchronous seam, and the snapshot
 * it appends is projected as a durable user-role message that supersedes the
 * previous one.
 */

import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { loadBridgeFile, resolveProjectId } from '../../cad-tools/src/invoke.ts'
import { UI_STATE_CONTEXT_NAME, renderUiStateSnapshot, type UiState } from './snapshot.ts'

export const name = 'cad-uistate'
export const inject = ['systemPrompt']

const READ_TIMEOUT_MS = 2000

interface AssembledContext {
  name: string
  text: string
}

interface PromptAssembly {
  contexts: AssembledContext[]
}

interface PluginContext {
  on: (
    event: 'system-prompt/assemble',
    listener: (
      assembly: PromptAssembly,
      context: unknown,
      next: () => Promise<PromptAssembly>,
    ) => Promise<PromptAssembly>,
  ) => unknown
}

const PLUGIN_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = join(PLUGIN_DIR, '..', '..', '..', '..', '..')

function runtimeRoot(): string {
  return process.env.CADH_RUNTIME_DIR || process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
}

/**
 * Read the current canvas state from the bridge.
 * @returns the state, or `null` when the bridge is down or slow.
 */
export async function readUiState(): Promise<UiState | null> {
  const bridge = loadBridgeFile(runtimeRoot())
  const origin = typeof bridge?.origin === 'string' ? bridge.origin.replace(/\/$/, '') : ''
  const projectId = resolveProjectId(bridge)
  if (origin === '' || projectId === '') return null
  try {
    const response = await fetch(
      `${origin}/api/v1/ui/state?project_id=${encodeURIComponent(projectId)}`,
      { headers: { accept: 'application/json' }, signal: AbortSignal.timeout(READ_TIMEOUT_MS) },
    )
    if (!response.ok) return null
    const body = await response.json() as { result?: unknown }
    const result = body.result
    return result !== null && typeof result === 'object' ? result as UiState : null
  } catch {
    // A missing snapshot degrades the answer; a thrown one would kill the turn.
    return null
  }
}

export function apply(ctx: PluginContext): void {
  ctx.on('system-prompt/assemble', async (_assembly, _context, next) => {
    const assembly = await next()
    const snapshot = renderUiStateSnapshot(await readUiState())
    if (snapshot === '') return assembly
    return {
      ...assembly,
      contexts: [
        ...assembly.contexts.filter((row) => row.name !== UI_STATE_CONTEXT_NAME),
        { name: UI_STATE_CONTEXT_NAME, text: snapshot },
      ],
    }
  })
}
