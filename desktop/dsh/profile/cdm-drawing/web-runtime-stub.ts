/** Provides `webRuntime` without mounting the dsh Web GUI dist. */
export const name = 'cdm-web-runtime'
export const inject = ['webServer']

export function apply(ctx: { provide: (name: string, value: unknown) => void }): void {
  ctx.provide('webRuntime', { lanAddresses: [], trustedHosts: [] })
}
