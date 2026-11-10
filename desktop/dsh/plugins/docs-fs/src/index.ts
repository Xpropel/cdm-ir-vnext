/**
 * @cdm-ir/dsh-docs-fs — retired empty shell (2026-08-22).
 *
 * Path fence / tools/pre-execute deny was removed by user decision.
 * The plugin is not mounted in cordis.patch.yml. ProjectLayout still
 * creates inbox/notes/uploads as file space, not as a tool restriction.
 */

export const name = 'cdm-docs-fs'
export const inject = ['tools']

export function apply(): void {
  // no-op: fence retired
}
