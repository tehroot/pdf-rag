/** Hands a text file to the browser as a download (a Blob URL; no request to the server). */
export function downloadText(name: string, type: string, body: string): void {
  const url = URL.createObjectURL(new Blob([body], { type: `${type};charset=utf-8` }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
  // the download has its own copy; a later revoke keeps slow browsers safe
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}
