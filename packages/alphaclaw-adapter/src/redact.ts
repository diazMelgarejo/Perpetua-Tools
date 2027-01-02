/** The contract's redaction rule: a value whose name looks secret never leaves the adapter. */
export const REDACTED = "[REDACTED]";

const SECRET_NAME = /token|secret|password|key|auth|credential/i;

export const isSecretName = (name: string): boolean => SECRET_NAME.test(name);

/** Copy JSON data with every secret-looking property replaced. Arrays stay arrays. */
export function redact(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(redact);
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(
    Object.entries(value).map(([name, entry]) => [name, isSecretName(name) ? REDACTED : redact(entry)])
  );
}

/** The names, such as `providers.0.apiKey`, that still hold the marker instead of a value. */
export function redactedNames(value: unknown, name = ""): string[] {
  if (value === REDACTED) return [name];
  if (!value || typeof value !== "object") return [];
  return Object.entries(value).flatMap(([key, entry]) => redactedNames(entry, name ? `${name}.${key}` : key));
}
