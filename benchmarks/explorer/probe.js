// Installed only in the disposable benchmark tab. No frame loop runs while idle.
(() => {
  const viewport = () => document.querySelector('.react-flow__viewport')
  const transform = () => viewport()?.style.transform
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve))
  const selected = id => document.querySelector('.inspector__meta .mono')?.textContent === id &&
    document.querySelector('.exp-node--selected')?.closest('[data-id]')?.dataset.id === id

  // Start at navigation, including the production assets and real Git graph request.
  const ready = (async () => {
    let prior, stable = 0
    while (performance.now() < 60000) {
      await frame()
      const value = transform()
      stable = value && value === prior && document.querySelector('.exp-node') ? stable + 1 : 0
      if (stable >= 2) return performance.now()
      prior = value
    }
    throw Error('Initial graph did not settle')
  })()

  let expected, start, selection, recording
  document.addEventListener('click', event => {
    if (!expected || event.target.closest('[data-id]')?.dataset.id !== expected) return
    const id = expected
    start = performance.now()
    selection = (async () => {
      while (performance.now() - start < 10000) {
        await frame()
        if (selected(id)) return performance.now() - start
      }
      throw Error('Inspector did not follow the graph selection')
    })()
  }, true)

  window.probe = {
    ready,
    arm(id) {
      if (selected(id)) throw Error('Expected a different experiment')
      expected = id
      selection = null
    },
    result() {
      expected = null
      if (!selection) throw Error('Missing graph click')
      return selection
    },
    // Find an uncovered point so a real drag cannot activate a card or the minimap.
    point() {
      const pane = document.querySelector('.react-flow__pane')
      const rect = pane.getBoundingClientRect()
      for (const u of [0.3, 0.15, 0.5, 0.7]) {
        for (const v of [0.45, 0.25, 0.65, 0.35]) {
          const x = rect.left + u * rect.width, y = rect.top + v * rect.height
          if (document.elementFromPoint(x, y) === pane) return [x, y]
        }
      }
      throw Error('No empty canvas point for dragging')
    },
    begin() {
      const ticks = [], transforms = []
      recording = { ticks, transforms }
      function sample(t) {
        if (!recording || recording.ticks !== ticks) return
        ticks.push(t)
        transforms.push(transform())
        requestAnimationFrame(sample)
      }
      requestAnimationFrame(sample)
      return frame()
    },
    async end() {
      await frame()
      await frame()
      const { ticks, transforms } = recording
      recording = null
      const moving = ticks.map((_, i) => i).filter(i => i && transforms[i] !== transforms[i - 1])
      if (moving.length < 2) throw Error('No sustained viewport movement detected')
      // Keep every interval between first and last movement, including slow frames.
      return ticks.slice(moving[0], moving.at(-1) + 1)
        .map((t, i) => t - ticks[moving[0] + i - 1])
    },
  }
})()
