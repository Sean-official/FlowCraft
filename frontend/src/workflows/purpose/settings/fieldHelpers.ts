import type {ValidationFieldProblem} from '../../ValidationField';

export function getNodeProblemPath(problem?: ValidationFieldProblem) {
  const path = problem?.location;
  if (path?.[0] === 'nodes' && typeof path[1] === 'number') {
    const step = path[2] === 'subflow' && path[3] === 'nodes' && typeof path[4] === 'number';
    return path.slice(step ? 5 : 2);
  }
  return [];
}

export function omitEntry<T>(entries: Record<string, T>, key: string) {
  const next = {...entries};
  delete next[key];
  return next;
}
