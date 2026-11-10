/**
 * Official-seam embed polish for the right drawer iframe.
 * Does not change dsh core: tapIndex on the served SPA index only.
 */
export const name = 'cdm-web-embed'
export const inject = ['webServer']

const EMBED_CSS = `
html, body, #root { height: 100%; margin: 0; overflow: hidden; }
/* Drawer is 240–420px; AppFrame already collapses the session rail below 1024px. */
`

const EMBED_SCRIPT = `<script data-cdm-embed>(() => {
  const theme = new URLSearchParams(location.search).get('cdm-theme')
  if (theme !== 'dark' && theme !== 'light') return
  const dark = theme === 'dark'
  document.documentElement.style.colorScheme = theme
  document.body.toggleAttribute('data-ds-dark-theme', dark)
})()</script>`

type WebServer = {
  tapIndex: (transform: (html: string) => string) => () => void
}

export function apply(ctx: { webServer: WebServer }): void {
  ctx.webServer.tapIndex((html) => {
    const style = `<style data-cdm-embed>${EMBED_CSS}</style>`
    let out = html.includes('</head>') ? html.replace('</head>', `${style}</head>`) : `${style}${html}`
    if (out.includes('</body>')) return out.replace('</body>', `${EMBED_SCRIPT}</body>`)
    return `${out}${EMBED_SCRIPT}`
  })
}
