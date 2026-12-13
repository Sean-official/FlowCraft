import type {Rect, XYPosition} from '@xyflow/react';

const clearance = 24;
const sides = [
  {axis: 'x', edge: 'max'},
  {axis: 'x', edge: 'min'},
  {axis: 'y', edge: 'max'},
  {axis: 'y', edge: 'min'},
] as const;

type Size = Pick<Rect, 'width' | 'height'>;
type Axis = keyof XYPosition;
type Side = typeof sides[number];
type Bounds = {min: XYPosition; max: XYPosition};

// These bounds describe the forbidden positions of the group's top-left corner.
function blockedPositions(rect: Rect, size: Size): Bounds {
  return {
    min: {x: rect.x - size.width - clearance, y: rect.y - size.height - clearance},
    max: {x: rect.x + rect.width + clearance, y: rect.y + rect.height + clearance},
  };
}

function contains(bounds: Bounds, axis: Axis, coordinate: number) {
  return bounds.min[axis] < coordinate && coordinate < bounds.max[axis];
}

function nearestAlongSide(blocked: readonly Bounds[], axis: Axis, across: Axis, normal: number, anchor: number) {
  let min = Infinity;
  let max = -Infinity;
  // Merge open intervals along the side. A point where intervals touch is available.
  for (const bounds of blocked) {
    if (!contains(bounds, axis, normal)) continue;
    const start = bounds.min[across];
    if (start >= max) {
      if (anchor < max || anchor <= start) break;
      min = start;
      max = bounds.max[across];
    } else {
      max = Math.max(max, bounds.max[across]);
    }
  }
  if (min < anchor && anchor < max) return anchor - min < max - anchor ? min : max;
  return anchor;
}

function nearestOnSide(parent: Rect, parentBounds: Bounds, blocked: readonly Bounds[], {axis, edge}: Side) {
  const across = axis === 'x' ? 'y' : 'x';
  const normalAnchor = parentBounds[edge][axis];
  const crossAnchor = parent[across];
  const byCrossStart = [...blocked].sort((left, right) => left.min[across] - right.min[across]);
  let normal = normalAnchor;
  let cross = nearestAlongSide(byCrossStart, axis, across, normalAnchor, crossAnchor);
  let distance = Math.abs(cross - crossAnchor);

  // Sliding any available position inward hits the anchor or the outward edge of an obstacle.
  const direction = edge === 'max' ? 1 : -1;
  const edges = [...new Set(blocked.map(bounds => bounds[edge][axis]))]
    .sort((left, right) => direction * (left - right));
  for (const boundary of edges) {
    const outward = direction * (boundary - normalAnchor);
    if (outward <= 0) continue;
    if (outward >= distance) break;
    const candidate = nearestAlongSide(byCrossStart, axis, across, boundary, crossAnchor);
    const candidateDistance = Math.hypot(outward, candidate - crossAnchor);
    if (candidateDistance < distance) {
      normal = boundary;
      cross = candidate;
      distance = candidateDistance;
    }
  }

  return {position: axis === 'x' ? {x: normal, y: cross} : {x: cross, y: normal}, distance};
}

export function placePurposeSubflow(parent: Rect, size: Size, obstacles: readonly Rect[], preferred?: XYPosition): XYPosition {
  const parentBounds = blockedPositions(parent, size);
  const blocked = [parentBounds, ...obstacles.map(rect => blockedPositions(rect, size))];
  if (preferred && !blocked.some(bounds => contains(bounds, 'x', preferred.x) && contains(bounds, 'y', preferred.y))) {
    return preferred;
  }

  let closest = nearestOnSide(parent, parentBounds, blocked, sides[0]);
  for (const side of sides.slice(1)) {
    if (!closest.distance) break;
    const candidate = nearestOnSide(parent, parentBounds, blocked, side);
    if (candidate.distance < closest.distance) closest = candidate;
  }
  return closest.position;
}
