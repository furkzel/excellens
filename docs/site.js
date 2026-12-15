const tr = document.documentElement.lang === 'tr'
for (const link of document.querySelectorAll('.languages a')) {
  link.addEventListener('click', () => { link.hash = location.hash })
}
function revealWorkspace() {
  const view = document.getElementById(location.hash.slice(1))
  if (view instanceof HTMLDetailsElement) view.open = true
}
window.addEventListener('hashchange', revealWorkspace)
revealWorkspace()

for (const code of document.querySelectorAll('pre code')) {
  const button = document.createElement('button')
  const label = tr ? 'Kopyala' : 'Copy'
  button.textContent = label
  button.setAttribute('aria-live', 'polite')
  code.parentElement.before(button)
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(code.textContent)
      button.textContent = tr ? 'Kopyalandı' : 'Copied'
    } catch {
      getSelection().selectAllChildren(code)
      button.textContent = 'Ctrl+C'
    }
    setTimeout(() => { button.textContent = label }, 1800)
  }
}
