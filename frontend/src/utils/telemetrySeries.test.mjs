import test from 'node:test'
import assert from 'node:assert/strict'
import { filterSeries, timeExtent } from './telemetrySeries.mjs'

test('comparison keeps original points intact and uses trailing samples', () => {
  const points = [[-3, 2], [-2, 8], [-1, 2], [0, 12]]
  const original = structuredClone(points)
  assert.deepEqual(filterSeries(points, 'moving_average', 3).map(point => point[1]), [2, 5, 4, 22 / 3])
  assert.deepEqual(filterSeries(points, 'median', 3).map(point => point[1]), [2, 5, 2, 8])
  assert.deepEqual(filterSeries(points, 'exponential', 3).map(point => point[1]), [2, 5, 3.5, 7.75])
  assert.deepEqual(points, original)
})

test('filters preserve missing values and restart at acquisition gaps', () => {
  const points = [[0, 2], [1, 8], [2, null], [3, 30], [4, 40], [20, 100], [21, 200]]
  for (const method of ['moving_average', 'median', 'exponential']) {
    const filtered = filterSeries(points, method, 3)
    assert.deepEqual(filtered[2], [2, null])
    assert.deepEqual(filtered[3], [3, 30])
    assert.deepEqual(filtered[5], [20, 100])
  }
})

test('negative timestamp axes fit the played interval without extending to zero', () => {
  const extent = timeExtent([[-75, 1], [-74.9, 2], [-74.8, 3]])
  assert.ok(extent.min < -75 && extent.min > -75.01)
  assert.ok(extent.max > -74.8 && extent.max < -74.79)
  const single = timeExtent([[-75, 1]])
  assert.ok(single.min < -75 && single.max > -75)
})
