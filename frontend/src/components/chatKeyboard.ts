import type { KeyboardEvent } from 'react'

/** Shared shortcuts for chat composers; IME confirmation must stay with the input method. */
export function handleChatKeyDown(event: KeyboardEvent<HTMLTextAreaElement>, onChange: (value: string) => void) {
  if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return
  event.preventDefault()
  if (event.repeat) return

  const input = event.currentTarget
  if (event.altKey) {
    // Insert explicitly: Alt+Enter does not produce a native newline in every browser.
    const nextLength = input.value.length - (input.selectionEnd - input.selectionStart) + 1
    if (input.maxLength >= 0 && nextLength > input.maxLength) return
    input.setRangeText('\n', input.selectionStart, input.selectionEnd, 'end')
    onChange(input.value)
    return
  }

  // Reuse the form's existing validation and in-flight request guards.
  input.form?.requestSubmit()
}
