const regionNames = (() => {
  try {
    return new Intl.DisplayNames(['en'], { type: 'region' })
  } catch {
    return null
  }
})()

/** "Germany (DE)"; "unknown" stays as it is. */
export function countryName(code: string): string {
  if (code === 'unknown') return 'unknown'
  let name: string | undefined
  try {
    name = regionNames?.of(code)
  } catch {
    name = undefined
  }
  return name && name !== code ? `${name} (${code})` : code
}
