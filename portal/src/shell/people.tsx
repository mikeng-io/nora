/** A steady hue for a person, from their id, so they keep one colour everywhere. */
export function hue(id: string): number {
  let h = 0x811c9dc5;
  for (const c of id) h = Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0;
  return h % 360;
}

type Person = { id: string; name: string };

export function Avatar({ person }: { person: Person }) {
  return (
    <span className="av" style={{ "--h": hue(person.id) } as React.CSSProperties} title={person.name}>
      {person.name.slice(0, 1).toUpperCase()}
    </span>
  );
}

export function Avatars({ people }: { people: Person[] }) {
  return (
    <span className="avs">
      {people.map((p) => (
        <Avatar key={p.id} person={p} />
      ))}
    </span>
  );
}

/** Names as a sentence: "Theo, Mei and Ravi". */
export function names(people: Person[]): string {
  const n = people.map((p) => p.name);
  return n.length < 2 ? (n[0] ?? "") : `${n.slice(0, -1).join(", ")} and ${n.at(-1)}`;
}
