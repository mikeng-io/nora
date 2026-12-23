import { FileText, Globe, Image, MapPin, MessageCircle, Monitor, Music2, UsersRound } from "lucide-react";
import type { ComponentType } from "react";
import type { Schemas } from "../api/client";
import { Arches } from "../shell/icons";

type Tool = Schemas["SystemTool"];

/** What she can do, as people think of it. Each gathers the tools of one or more groups. Its name holds for any of them; its line is said only where she has every tool that it speaks of. */
const ABILITIES = [
  { id: "chat", of: ["chat"], Icon: MessageCircle, needs: ["message_send", "transcript_search", "poll_create"] },
  { id: "memory", of: ["memory"], Icon: Arches, needs: ["graph_commit", "graph_dispute"] },
  { id: "people", of: ["people"], Icon: UsersRound, needs: ["member_search"] },
  { id: "places", of: ["places"], Icon: MapPin, needs: ["place_read", "route_search"] },
  { id: "web", of: ["web", "social"], Icon: Globe, needs: ["web_search", "web_fetch"] },
  { id: "media", of: ["media"], Icon: Image, needs: ["media_fetch", "image_create"] },
  { id: "music", of: ["music"], Icon: Music2, needs: ["music_play", "music_update"] },
  { id: "documents", of: ["documents"], Icon: FileText, needs: ["document_publish", "document_revise"] },
  { id: "work", of: ["computer", "jobs", "other"], Icon: Monitor, needs: ["math_run", "subagent_create"] },
] as const satisfies { id: string; of: Tool["group"][]; Icon: ComponentType<{ className?: string }>; needs: string[] }[];

/** The abilities that she has here, with what each is made of. A tool of a group that is not known yet goes with the last, and so does reading what others post where she cannot search the web. */
export function abilities(tools: Tool[]) {
  const at = (of: readonly string[], tool: Tool) => of.indexOf(tool.group), has = (needs: readonly string[]) => needs.every((id) => tools.some((tool) => tool.id === id));
  const place = (tool: Tool) => ABILITIES.find(({ id, of, needs }) => at(of, tool) >= 0 && (id !== "web" || has(needs))) ?? ABILITIES.at(-1)!;
  return ABILITIES.map((ability) => {
    const hers = tools.filter((tool) => place(tool) === ability).sort((a, b) => at(ability.of, a) - at(ability.of, b));
    return { ...ability, tools: hers, told: has(ability.needs) };
  }).filter(({ tools: hers }) => hers.length);
}
