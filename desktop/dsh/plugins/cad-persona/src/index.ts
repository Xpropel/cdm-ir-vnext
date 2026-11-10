/**
 * @cdm-ir/dsh-cad-persona — host-plane static Chinese persona sections.
 * Replaces the phase-1 temporary identity in cad-tools.
 */

import { CAD_PERSONA_SECTIONS } from './sections.ts'

export const name = 'cad-persona'
export const inject = ['systemPrompt']

export function apply(ctx: {
  systemPrompt?: { section: (row: { name: string; order: number; text: string }) => void }
}): void {
  const skip = process.env.CDM_SKIP_TOOL_CONCURRENCY === '1'
  for (const section of CAD_PERSONA_SECTIONS) {
    if (skip && section.name === 'cdm:tool-concurrency') continue
    ctx.systemPrompt?.section({
      name: section.name,
      order: section.order,
      text: section.text,
    })
  }
}
