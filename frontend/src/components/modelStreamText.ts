/** Decode only complete characters from a possibly unfinished JSON string. */
function readString(raw: string, start: number) {
  let value = '', i = start + 1
  const escapes: Record<string, string> = { '"': '"', '\\': '\\', '/': '/', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t' }
  for (; i < raw.length; i++) {
    const char = raw[i]
    if (char === '"') return { value, end: i + 1, complete: true }
    if (char !== '\\') { value += char; continue }
    const next = raw[++i]
    if (next === 'u') {
      const hex = raw.slice(i + 1, i + 5)
      if (!/^[0-9a-f]{4}$/i.test(hex)) break
      value += String.fromCharCode(parseInt(hex, 16)); i += 4
    } else if (next in escapes) value += escapes[next]
    else break
  }
  return { value: value.replace(/[\uD800-\uDBFF]$/, ''), end: raw.length, complete: false }
}

/** Preview the root answer field, never nested evidence, tool arguments or raw JSON. */
export function answerPrefix(input: string) {
  const raw = input.trimStart().replace(/^```(?:json)?[ \t]*\r?\n/i, '')
  if (!raw.startsWith('{')) return ''
  let depth = 0
  for (let i = 0; i < raw.length; i++) {
    if (raw[i] === '{' || raw[i] === '[') depth++
    else if (raw[i] === '}' || raw[i] === ']') depth--
    else if (raw[i] === '"') {
      const token = readString(raw, i)
      if (!token.complete) return ''
      let next = token.end
      while (next < raw.length && /\s/.test(raw[next])) next++
      if (depth === 1 && token.value === 'answer' && raw[next] === ':') {
        next++
        while (next < raw.length && /\s/.test(raw[next])) next++
        return raw[next] === '"' ? readString(raw, next).value : ''
      }
      i = token.end - 1
    }
  }
  return ''
}
