/**
 * Holds what a caller sent to the shapes of the committed contract document, so that no shape is
 * written here a second time. It knows the words the document uses; one it does not know stops the
 * start, because an unread rule is a rule not kept.
 */
export class Malformed extends Error {}

const REF = '#/components/schemas/';
/** Said of a shape, and no rule. */
const ABOUT = new Set(['title', 'description', 'default', 'discriminator']);
const INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;

const refuse = (said) => { if (!said) throw new Malformed(); };
const length = (text) => [...text].length;

const TYPES = {
  object: (v) => typeof v === 'object' && v !== null && !Array.isArray(v),
  array: Array.isArray,
  string: (v) => typeof v === 'string',
  integer: Number.isSafeInteger,
  number: Number.isFinite,
  boolean: (v) => typeof v === 'boolean',
  null: (v) => v === null,
};
const FORMATS = { 'date-time': (v) => INSTANT.test(v) && !Number.isNaN(Date.parse(v)) };

/** By keyword, what makes its check out of the value the schema gives it. */
const RULES = {
  type: (name) => (v) => refuse(TYPES[name](v)),
  const: (only) => (v) => refuse(v === only),
  enum: (words) => (v) => refuse(words.includes(v)),
  format: (name) => (v) => refuse(typeof v !== 'string' || FORMATS[name](v)),
  pattern: (source) => {
    const found = new RegExp(source, 'u');
    return (v) => refuse(typeof v !== 'string' || found.test(v));
  },
  minLength: (n) => (v) => refuse(typeof v !== 'string' || length(v) >= n),
  maxLength: (n) => (v) => refuse(typeof v !== 'string' || length(v) <= n),
  minimum: (n) => (v) => refuse(typeof v !== 'number' || v >= n),
  maximum: (n) => (v) => refuse(typeof v !== 'number' || v <= n),
  minItems: (n) => (v) => refuse(!Array.isArray(v) || v.length >= n),
  maxItems: (n) => (v) => refuse(!Array.isArray(v) || v.length <= n),
};
const SHAPING = new Set(['$ref', 'anyOf', 'items', 'properties', 'required', 'additionalProperties']);

/** The check of one shape: it answers the value, what it leaves out filled in, or throws. */
export function reader(schema, schemas) {
  if (schema.$ref) return reader(schemas[schema.$ref.slice(REF.length)], schemas);
  const rules = [];
  for (const [word, said] of Object.entries(schema)) {
    if (ABOUT.has(word) || SHAPING.has(word)) continue;
    if (!Object.hasOwn(RULES, word) || (word === 'type' && !Object.hasOwn(TYPES, said))
        || (word === 'format' && !Object.hasOwn(FORMATS, said))) {
      throw new Error(`the contract document says \`${word}\`, which this bridge cannot check`);
    }
    rules.push(RULES[word](said));
  }
  const forms = schema.anyOf?.map((form) => reader(form, schemas));
  const items = schema.items && reader(schema.items, schemas);
  const fields = Object.entries(schema.properties ?? {}).map(([name, field]) => (
    { name, read: reader(field, schemas), field }));
  const known = new Set(fields.map(({ name }) => name));
  const others = typeof schema.additionalProperties === 'object'
    ? reader(schema.additionalProperties, schemas) : null;
  const closed = schema.additionalProperties === false;

  return (value) => {
    for (const rule of rules) rule(value);
    if (forms) return firstOf(forms, value);
    if (Array.isArray(value)) return items ? value.map(items) : value;
    if (!TYPES.object(value)) return value;
    for (const name of schema.required ?? []) refuse(Object.hasOwn(value, name));
    const read = new Map();
    for (const [name, said] of Object.entries(value)) {
      if (known.has(name)) continue;
      refuse(!closed);
      read.set(name, others ? others(said) : said);
    }
    for (const { name, read: readField, field } of fields) {
      if (Object.hasOwn(value, name)) read.set(name, readField(value[name]));
      else if (Object.hasOwn(field, 'default')) read.set(name, structuredClone(field.default));
    }
    return Object.fromEntries(read); // `__proto__` is a name like any other here
  };
}

function firstOf(forms, value) {
  for (const form of forms) {
    try {
      return form(value);
    } catch (err) {
      if (!(err instanceof Malformed)) throw err;
    }
  }
  throw new Malformed();
}

/** One reader for each body a route takes, by the word that tells them apart. */
export function bodies(document, route, word) {
  const { schemas } = document.components;
  const { schema } = document.paths[route].post.requestBody.content['application/json'];
  return new Map(schema.oneOf.map((form) => {
    const shape = schemas[form.$ref.slice(REF.length)];
    return [shape.properties[word].const, reader(shape, schemas)];
  }));
}
