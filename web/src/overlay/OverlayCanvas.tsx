import { useEffect, useRef } from 'react'
import { toRgba } from './decode'
import styles from './PageView.module.css'

/**
 * One canvas pixel per square (h × w), multiplied onto the page image: the paper takes the
 * color, the black text stays black. CSS stretches the canvas over the image, and the browser
 * scales it with bilinear smoothing (O1e). The squares cover the whole page, as in the model.
 */
export function OverlayCanvas({
  values,
  h,
  w,
  opacity,
}: {
  values: Uint8Array
  h: number
  w: number
  opacity: number
}) {
  const ref = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const canvas = ref.current
    const ctx = canvas?.getContext('2d')
    if (!canvas || !ctx) return
    canvas.width = w
    canvas.height = h
    ctx.putImageData(new ImageData(toRgba(values) as Uint8ClampedArray<ArrayBuffer>, w, h), 0, 0)
  }, [values, h, w])

  return (
    <div className={styles.overlayLayers} style={{ opacity }} aria-hidden>
      <canvas ref={ref} className={styles.overlay} data-testid="overlay" />
    </div>
  )
}
