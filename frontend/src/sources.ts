export type Source = {
  document_id: string
  name: string
  label: string
  text: string
  quote?: string
  section_index?: number
}

export type TextSection = { label: string; text: string }

function quotePattern(quote: string) {
  const words = quote.trim().slice(0, 650).split(/\s+/u)
  if (!words[0]) return null
  const pattern = words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+')
  return new RegExp(pattern, 'u')
}

export function locateSource(sections: TextSection[], source: Source) {
  const label = source.label.replace(/ · п\. \d+(?:\.\d+)+$/u, '')
  const quote = source.quote ?? source.text
  const pattern = quotePattern(quote)
  const quoted = (index: number) => ({ index, match: pattern?.exec(sections[index].text) ?? null })
  const anchor = source.section_index
  if (anchor !== undefined && sections[anchor]?.label === label) return quoted(anchor)

  let firstLabel: number | undefined
  for (let index = 0; index < sections.length; index++) {
    if (sections[index].label !== label) continue
    firstLabel ??= index
    const found = quoted(index)
    if (found.match) return found
  }
  if (firstLabel !== undefined) return { index: firstLabel, match: null }

  // Before anchors were saved, a historical citation can still locate its unique text.
  const prefix = quote.trim().split(/\s+/u).slice(0, 9).join(' ')
  const prefixPattern = prefix.length >= 22 ? quotePattern(prefix) : null
  const partialMatches = []
  for (let index = 0; index < sections.length; index++) {
    const found = quoted(index)
    if (found.match) return found
    if (prefixPattern?.test(sections[index].text)) partialMatches.push(found)
  }
  return partialMatches.length === 1 ? partialMatches[0] : undefined
}
