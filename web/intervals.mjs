export function subtractIntervals(intervals, cuts) {
  for (const [low, high] of cuts) {
    intervals = intervals.flatMap(([a, b]) => high <= a || low >= b ? [[a, b]]
      : [...(low > a ? [[a, low]] : []), ...(high < b ? [[high, b]] : [])]);
  }
  return intervals;
}
