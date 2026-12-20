// Keeps the thumbnails the next move may show decoded: an LRU of Image objects by URL.
const MAX = 2000
const cache = new Map<string, HTMLImageElement>()

// load and decode one thumbnail, or mark it as recently used
export function want(url: string): void {
  const hit = cache.get(url)
  if (hit) { cache.delete(url); cache.set(url, hit); return }
  const im = new Image()
  im.decoding = 'async'
  im.src = url
  im.decode().catch(() => {})
  cache.set(url, im)
  while (cache.size > MAX) cache.delete(cache.keys().next().value as string)
}

export function preload(urls: string[]): void { for (const u of urls) want(u) }
