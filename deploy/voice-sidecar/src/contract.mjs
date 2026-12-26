// The part of Nora's API this process serves, from the document that is committed for it
// (`contract.json`, made by `make api-contract` from nora/voice/adapters/contract.py). What a body
// may say is read from there and nowhere else, so the two halves cannot drift apart.

import { readFileSync } from 'node:fs';

export const DOCUMENT = JSON.parse(readFileSync(new URL('../contract.json', import.meta.url), 'utf8'));

const REF = '#/components/schemas/';
const SCHEMAS = DOCUMENT.components.schemas;
const SUBMIT = DOCUMENT.paths['/v1/voice/operations'].post;
const BODIES = SUBMIT.requestBody.content['application/json'].schema.discriminator.mapping;

/** The kinds this process does. */
export const KINDS = new Set(SUBMIT['x-nora-operation-kinds']);

const TYPES = {
  string: (v) => typeof v === 'string',
  boolean: (v) => typeof v === 'boolean',
  integer: (v) => Number.isInteger(v),
  number: (v) => typeof v === 'number' && Number.isFinite(v),
  null: (v) => v === null,
  array: Array.isArray,
  object: (v) => v !== null && typeof v === 'object' && !Array.isArray(v),
};
// What says nothing about whether a value fits. A word that is in neither list stops the start:
// a rule this does not know would otherwise be a rule nobody keeps.
const NOTES = new Set(['title', 'description', 'default', 'examples']);
const RULES = {
  type: (v, want) => TYPES[want](v),
  const: (v, want) => v === want,
  enum: (v, want) => want.includes(v),
  // Counted as the document counts, in characters and not in UTF-16 units.
  minLength: (v, want) => typeof v !== 'string' || v.length >= 2 * want || [...v].length >= want,
  maxLength: (v, want) => typeof v !== 'string' || v.length <= want || (v.length <= 2 * want && [...v].length <= want),
  pattern: (v, want) => typeof v !== 'string' || new RegExp(want, 'u').test(v),
  minimum: (v, want) => typeof v !== 'number' || v >= want,
  maximum: (v, want) => typeof v !== 'number' || v <= want,
  anyOf: (v, want) => want.some((one) => fits(v, one)),
  $ref: (v, want) => fits(v, SCHEMAS[want.slice(REF.length)]),
  required: (v, want) => !TYPES.object(v) || want.every((name) => Object.hasOwn(v, name)),
  properties: (v, want) => !TYPES.object(v)
    || Object.entries(want).every(([name, one]) => !Object.hasOwn(v, name) || fits(v[name], one)),
  additionalProperties: (v, want, schema) => want !== false || !TYPES.object(v)
    || Object.keys(v).every((name) => Object.hasOwn(schema.properties, name)),
};

function fits(value, schema) {
  return Object.entries(schema).every(([word, want]) => NOTES.has(word) || RULES[word](value, want, schema));
}

function known(schema) {
  for (const [word, want] of Object.entries(schema)) {
    if (!NOTES.has(word) && !RULES[word]) throw new Error(`contract.json uses \`${word}\`, which nothing here checks`);
    if (word === 'properties') Object.values(want).forEach(known);
    if (word === 'anyOf') want.forEach(known);
    if (word === '$ref') known(SCHEMAS[want.slice(REF.length)]);
  }
}
for (const ref of Object.values(BODIES)) known({ $ref: ref });
const ID = DOCUMENT.paths['/v1/voice/operations/{id}'].get.parameters.find((one) => one.name === 'id').schema;
known(ID);

/** Whether a body is an operation the document describes. */
export function isOperation(body) {
  return TYPES.object(body) && typeof body.kind === 'string' && Object.hasOwn(BODIES, body.kind)
    && fits(body, { $ref: BODIES[body.kind] });
}

/** Whether a path names an operation in the form an identity has. */
export const isOperationId = (id) => fits(id, ID);
