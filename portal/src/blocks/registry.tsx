import { nestedToFlat } from "@json-render/core";
import { defineRegistry, JSONUIProvider, Renderer } from "@json-render/react";
import { useMemo } from "react";
import { Card, Draft, Moment, NamedPlaces, Offer, OfferCompare, Open } from "../cards/records";
import { catalog, type BlockName, type CardProps, type Node, type Props } from "./blocks";
import { Chart } from "./Chart";
import { Options } from "./Compare";
import { Diagram } from "./Diagram";
import { List } from "./List";
import { Facts, Figure, Grid, More, Note, Page, Section, Table, Text } from "./parts";
import { Pictures } from "./Pictures";
import { Places, Plan } from "./Places";
import { Schedule } from "./Schedule";

const Map = ({ props }: { props: Props<"Map"> | CardProps<"Map"> }) => ("places" in props ? <Places props={props} /> : "ids" in props ? <NamedPlaces {...props} /> : <Moment {...props} />);
const Compare = ({ props }: { props: Props<"Compare"> | CardProps<"Compare"> }) => ("offer" in props ? <OfferCompare {...props} /> : <Options of={props.options} />);

/** Every block, drawn in the portal's own look: for a document, a slide, paper and a card alike. */
const components = {
  Page, Section, Grid, Text, Figure, Facts, List, Plan, Pictures, Map, Compare, Table, Schedule, Chart, Diagram, Note, More, Card, Offer, Draft, Open,
} satisfies { [N in BlockName]: unknown };
const { registry } = defineRegistry(catalog, { components: components as never });

/** Draws one block and all that is inside it. It takes only what `parseBlocks` let through. */
export function Drawn({ of }: { of: Node }) {
  const spec = useMemo(() => nestedToFlat(of as unknown as Record<string, unknown>), [of]);
  return <JSONUIProvider registry={registry}><Renderer spec={spec} registry={registry} /></JSONUIProvider>;
}
