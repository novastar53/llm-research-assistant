import { useRef, useState } from 'react'

export function ImageCanvas({ src, alt }: { src: string; alt: string }) {
  const [zoom, setZoom] = useState(1)
  const [failed, setFailed] = useState(false)
  const [width, setWidth] = useState(0)
  const area = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; y: number }>()
  function resize(next: number) {
    const view = area.current!
    if (zoom === 1) setWidth(view.querySelector('img')!.clientWidth)
    const ratio = next / zoom
    const left = next === 1 ? 0 : (view.scrollLeft + view.clientWidth / 2) * ratio - view.clientWidth / 2
    const top = next === 1 ? 0 : (view.scrollTop + view.clientHeight / 2) * ratio - view.clientHeight / 2
    setZoom(next)
    requestAnimationFrame(() => view.scrollTo(left, top))
  }
  if (failed) return <p className="reader-message error" role="alert">Unable to load this image at the selected commit.</p>
  return <div className="reader-image">
    <div ref={area} className="reader-canvas" onPointerDown={event => {
      const view = event.currentTarget
      view.setPointerCapture(event.pointerId)
      drag.current = { x: view.scrollLeft + event.clientX, y: view.scrollTop + event.clientY }
    }} onPointerMove={event => {
      if (drag.current) event.currentTarget.scrollTo(drag.current.x - event.clientX, drag.current.y - event.clientY)
    }} onLostPointerCapture={() => { drag.current = undefined }}>
      <img src={src} alt={alt} draggable={false}
        onError={() => setFailed(true)} onLoad={event => setWidth(event.currentTarget.clientWidth || event.currentTarget.naturalWidth)}
        style={zoom === 1 ? {} : { width: width * zoom, maxWidth: 'none', maxHeight: 'none' }} />
    </div>
    <div className="reader-zoom">
      <button disabled={!width || zoom <= 1} aria-label="Zoom out" onClick={() => resize(zoom / 2)}>−</button>
      <button onClick={() => resize(1)}>Fit</button>
      <button disabled={!width || zoom >= 8} aria-label="Zoom in" onClick={() => resize(zoom * 2)}>+</button>
    </div>
  </div>
}
