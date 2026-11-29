export function pointInBay(point, bay) {
  const polygon = bay.polygon;
  const signs = polygon.map((a, i) => {
    const b = polygon[(i + 1) % polygon.length];
    return (b[0] - a[0]) * (point.y - a[1]) - (b[1] - a[1]) * (point.x - a[0]);
  });
  return signs.every(value => value >= -1e-6) || signs.every(value => value <= 1e-6);
}

export function taxiQueueClear(point, heading, taxis, driving) {
  const axes = angle => [Math.cos(angle), Math.sin(angle)];
  return taxis.every(taxi => {
    const directions = [axes(heading), axes(taxi.heading)];
    const dx = taxi.point[0] - point.x, dy = taxi.point[1] - point.y;
    return [...directions, ...directions.map(([x, y]) => [-y, x])].some(([ux, uy]) => {
      const support = directions.reduce((total, [x, y]) => total
        + Math.abs(ux * x + uy * y) * driving.taxi_length / 2
        + Math.abs(-ux * y + uy * x) * driving.taxi_width / 2, 0);
      return Math.abs(dx * ux + dy * uy) >= support + .15;
    });
  });
}

export function bayIntervals(a, b, bay, inset = 0) {
  const polygon = bay.polygon;
  const area = polygon.reduce((sum, p, i) => {
    const next = polygon[(i + 1) % polygon.length];
    return sum + p[0] * next[1] - next[0] * p[1];
  }, 0);
  const sign = area < 0 ? -1 : 1;
  let low = 0, high = 1;
  for (let i = 0; i < polygon.length; i++) {
    const p = polygon[i], q = polygon[(i + 1) % polygon.length];
    const dx = q[0] - p[0], dy = q[1] - p[1];
    const first = sign * (dx * (a[1] - p[1]) - dy * (a[0] - p[0])) - inset * Math.hypot(dx, dy);
    const delta = sign * (dx * (b[1] - a[1]) - dy * (b[0] - a[0]));
    if (Math.abs(delta) < 1e-10) {
      if (first < 0) return [];
    } else if (delta > 0) low = Math.max(low, -first / delta);
    else high = Math.min(high, -first / delta);
  }
  return high > low ? [[low, high]] : [];
}
