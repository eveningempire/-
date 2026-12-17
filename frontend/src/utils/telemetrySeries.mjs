// Display-only filtering: never change uploaded samples or detector inputs.
export const numericValue = value => value !== null && value !== undefined && String(value).trim() !== '' && Number.isFinite(Number(value)) ? Number(value) : null

export function samplePeriod(points) {
  const periods = points.slice(1).map((point, i) => point[0] - points[i][0]).filter(value => value > 0 && Number.isFinite(value)).sort((a, b) => a - b)
  return periods.length ? periods[Math.floor(periods.length / 2)] : null
}

export function filterSeries(points, method, windowSize = 5) {
  const size = Math.max(1, Math.floor(Number(windowSize) || 1))
  const period = samplePeriod(points)
  const alpha = 2 / (size + 1)
  let history = [], smoothed = null, previousTime = null
  return points.map(([time, raw]) => {
    const value = numericValue(raw)
    if (value === null || (previousTime !== null && (time <= previousTime || (period && time - previousTime > 5 * period)))) {
      history = []
      smoothed = null
    }
    previousTime = time
    if (value === null) return [time, null]
    history.push(value)
    if (history.length > size) history.shift()
    if (method === 'moving_average') smoothed = history.reduce((sum, item) => sum + item, 0) / history.length
    else if (method === 'median') {
      const sorted = [...history].sort((a, b) => a - b), middle = Math.floor(sorted.length / 2)
      smoothed = sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
    } else if (method === 'exponential') smoothed = smoothed === null ? value : alpha * value + (1 - alpha) * smoothed
    else smoothed = value
    return [time, smoothed]
  })
}

export function timeExtent(points) {
  const times = points.map(point => point[0]).filter(Number.isFinite)
  if (!times.length) return {}
  const min = Math.min(...times), max = Math.max(...times)
  const padding = max > min ? (max - min) * 0.02 : 0.05
  return { min: min - padding, max: max + padding }
}
