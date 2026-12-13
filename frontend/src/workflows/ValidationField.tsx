import './validation-field.css';

export type ValidationFieldProblem = {field?: string; message: string; location?: (string | number)[]};

export function invalidControl(message: string | undefined, id: string, invalid = false) {
  return {
    'data-problem-focus': message ? 'true' : undefined,
    'aria-invalid': Boolean(message || invalid) || undefined,
    'aria-describedby': message ? id : undefined,
  };
}

export function invalidSection(message: string | undefined, id: string) {
  return message ? {'data-validation-section-error': 'true', 'data-problem-focus': 'true',
    'aria-describedby': id, tabIndex: -1} : undefined;
}

export function ValidationFieldMessage({id, message}: {id: string; message?: string}) {
  return message ? <small id={id} className="validation-field-message">{message}</small> : null;
}
