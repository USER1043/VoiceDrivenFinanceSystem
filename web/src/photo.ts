// Shrinks a photo before upload: quicker on mobile data, and re-encoding as JPEG also converts
// iPhone HEIC pictures and drops the location stored inside them.

const MAX_PIXELS = 3_000_000
const MAX_SIDE = 4000

/**
 * The size to draw at. Limited by area rather than by the long side, because a long, narrow
 * receipt squeezed to a fixed height would be too thin to read.
 */
export function fitWithin(width: number, height: number) {
  const scale = Math.min(1, Math.sqrt(MAX_PIXELS / (width * height)), MAX_SIDE / Math.max(width, height))
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) }
}

export async function shrinkPhoto(file: File): Promise<Blob> {
  const url = URL.createObjectURL(file)
  try {
    const image = new Image()
    image.src = url
    await image.decode().catch(() => {
      throw new Error("That file isn't a picture this phone can open.")
    })
    const { width, height } = fitWithin(image.naturalWidth, image.naturalHeight)
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const context = canvas.getContext('2d')
    if (!context) throw new Error("Couldn't prepare the photo.")
    context.fillStyle = '#ffffff' // transparent screenshots would otherwise turn black
    context.fillRect(0, 0, width, height)
    context.drawImage(image, 0, 0, width, height)
    return await new Promise((resolve, reject) =>
      canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("Couldn't prepare the photo."))), 'image/jpeg', 0.85),
    )
  } finally {
    URL.revokeObjectURL(url)
  }
}
