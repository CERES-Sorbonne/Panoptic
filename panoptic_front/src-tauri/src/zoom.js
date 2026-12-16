// Injected into every page of the window (launcher and UI served by the backend):
// Ctrl/Cmd + "+", "-", "0" zoom the whole interface, the level is kept by the app.
(function () {
  const invoke = (action) => window.__TAURI_INTERNALS__.invoke('zoom', { action })

  let toast, toastTimer
  function showLevel(level) {
    if (!document.body) return
    if (!toast) {
      toast = document.createElement('div')
      toast.style.cssText = 'position:fixed;top:12px;right:12px;z-index:2147483647;padding:4px 10px;'
        + 'border-radius:6px;background:rgba(40,40,40,.85);color:#fff;font:13px sans-serif;pointer-events:none'
    }
    toast.textContent = Math.round(level * 100) + ' %'
    document.body.appendChild(toast)
    clearTimeout(toastTimer)
    toastTimer = setTimeout(() => toast.remove(), 1200)
  }

  window.addEventListener('DOMContentLoaded', () => invoke('apply').catch(() => {}))

  window.addEventListener('keydown', (event) => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey) return
    let action
    if (event.key === '+' || event.key === '=') action = 'in'
    else if (event.key === '-') action = 'out'
    else if (event.code === 'Digit0' || event.code === 'Numpad0') action = 'reset'
    else return
    event.preventDefault()
    invoke(action).then(showLevel).catch(() => {})
  }, true)
})()
