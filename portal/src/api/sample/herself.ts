// What the sample says that Nora can do and has learned, in the shape and with the ids that she serves.
import type { Schemas } from "../client";
import { ago, nothing, ok, page, UNIT } from "./common";

type Skill = Schemas["SystemSkill"];
type Row = [id: string, group: Schemas["SystemTool"]["group"], title: string, description: string | null];
const TOOLS: Row[] = [
  ["activity_query", "people", "What somebody played", "Looks back at what somebody in the room played, and when."],
  ["activity_read", "people", "Who is online", "Sees who in the room is online, playing or in a voice channel now."],
  ["computer_cancel", "computer", "Stop a task", "Stops a task on her computer."],
  ["computer_capture", "computer", "Picture of a page", "Takes a picture of a page open on her computer."],
  ["computer_edit", "computer", "Change a file", "Changes part of a file on her computer."],
  ["computer_export", "computer", "Hand over a file", "Hands over a file she made on her computer."],
  ["computer_import", "computer", "Copy in a file", "Copies a file that somebody sent or linked onto her computer."],
  ["computer_read", "computer", "Read a file", "Reads a file on her computer."],
  ["computer_run", "computer", "Run a program", "Runs a program on a computer of her own."],
  ["computer_session_list", "computer", "Work on her computer", "Lists the work on her computer."],
  ["computer_write", "computer", "Write a file", "Writes a file on her computer."],
  ["document_list", "documents", "List the documents", "Lists the documents."],
  ["document_publish", "documents", "Make a document", "Makes a document that people open in the web app."],
  ["document_read", "documents", "Read a document", "Reads a document."],
  ["document_revise", "documents", "Change a document", "Changes a document that is already there."],
  ["document_set_status", "documents", "Archive or delete a document", "Archives, deletes or restores a document."],
  ["file_fetch", "documents", "Read a shared file", "Reads a file somebody shared a link to, such as a document or a spreadsheet."],
  ["graph_commit", "memory", "Note what she means to do", "Notes what she means to do, so that it is followed up."],
  ["graph_dispute", "memory", "Put a memory right", "Takes note when somebody says that something she remembers is wrong, or asks her to forget it."],
  ["graph_read", "memory", "Open a memory", "Opens one thing she remembers, with what it rests on."],
  ["graph_search", "memory", "Search her memory", "Searches what she remembers."],
  ["image_create", "media", "Make a picture", "Draws a picture, or changes one."],
  ["location_query", "places", "Where somebody has been", "Looks back at where somebody in the room who shares their location has been."],
  ["location_read", "places", "Where somebody is", "Sees where somebody in the room who shares their location is now."],
  ["math_run", "other", "Work out a sum", "Works out a calculation exactly."],
  ["media_fetch", "media", "Look at a picture or a video", "Looks at a picture or a video, or listens to a voice note."],
  ["media_search", "media", "Find a picture or a clip", "Finds a picture or a clip that was sent or made before."],
  ["member_list", "people", "Who is in the room", "Lists who is in the room."],
  ["member_search", "people", "Names and nicknames", "Works out who a name or nickname means."],
  ["member_update", "people", "Manage members", "Manages the members of a room when somebody who may do so asks."],
  ["message_send", "chat", "Send a message", "Sends a message, which is the only way she speaks in a chat."],
  ["music_cancel", "music", "Skip or stop the music", "Skips a song, or turns the music off."],
  ["music_play", "music", "Play a song", "Plays a song for the group."],
  ["music_read", "music", "What is playing", "Tells what is playing and what comes next."],
  ["music_update", "music", "Change what comes next", "Changes which song comes next, or how loud the music is."],
  ["observation_query", "chat", "What changed in the room", "Looks up what changed in the room, such as its name, its members or its pins."],
  ["place_list", "places", "Named places", "Lists the places that people here have given a name."],
  ["place_read", "places", "Look up a place", "Looks up a public place, such as its address and opening hours."],
  ["poll_create", "chat", "Start a poll", "Starts a poll in the room."],
  ["poll_list", "chat", "Polls in the room", "Lists the polls held in the room."],
  ["poll_read", "chat", "How a poll stands", "Reads how a poll stands."],
  ["poll_vote", "chat", "Vote in a poll", "Votes in a poll when somebody asks her to."],
  ["recognition_cancel", "people", "Turn face recognition off", null],
  ["room_list", "chat", "Her rooms", "Lists the rooms she is in."],
  ["route_search", "places", "Find a route", "Finds how to get from one place to another and how long it takes."],
  ["routine_read", "places", "Usual whereabouts", "Tells where somebody who shares their location usually is at a given hour."],
  ["social_engage", "social", "Like or save a post", "Likes or saves a post on a social network."],
  ["social_fetch", "social", "Open a post or an account", "Opens a post or an account on a social network."],
  ["social_publish", "social", "Comment on a post", "Leaves a public comment under a member's post on a social network."],
  ["social_read", "social", "Recorded stories and posts", "Reads the recorded stories and posts of people who let her follow them."],
  ["social_relation", "social", "Follow an account", "Follows or unfollows an account on a social network."],
  ["social_search", "social", "Search a social network", "Searches a social network for accounts or posts."],
  ["subagent_cancel", "jobs", "Stop a background job", "Stops a job in the background."],
  ["subagent_create", "jobs", "Start a background job", "Hands a long job to a helper that works in the background."],
  ["subagent_list", "jobs", "List the background jobs", "Lists the jobs in the background."],
  ["subagent_read", "jobs", "How a background job is going", "Reads how a job in the background is going, or what came of it."],
  ["transcript_read", "chat", "Read earlier messages", "Reads back earlier messages."],
  ["transcript_search", "chat", "Search the chat", "Searches what was said in the room."],
  ["video_create", "media", "Make a video clip", "Makes a short video clip."],
  ["web_browse", "web", "Use a web page", "Uses a web page that has to be clicked or searched before it shows anything."],
  ["web_fetch", "web", "Read a web page", "Opens a web page and reads it."],
  ["web_search", "web", "Search the web", "Looks something up on the web."],
];
export const toolList = (): Schemas["tools.list"] => ok(page(TOOLS.map(([id, group, title, description]) => ({ id, title, group, description })), "id"));

const authored = (id: string, title: string, when: string): Skill => ({ id, title, kind: "authored", when, unit: null, learned_at: null, rests_on: null, state: null });
const learned = (id: string, when: string | null, days: number, rests_on: number, state: Skill["state"]): Skill =>
  ({ id, title: id.replaceAll("-", " ").replace(/^./, (c) => c.toUpperCase()), kind: "learned", when, unit: UNIT, learned_at: ago(24 * days), rests_on, state });

/** What was written for her, and with a unit what she learned there; nothing for a unit that is not the reader's. */
export function skillList(unit: string | null): Schemas["skills.list"] {
  if (unit && unit !== UNIT) return nothing();
  return ok(page([
    authored("computer-use", "Working on her computer", "When a task needs code, files or a browser on a computer of her own."),
    authored("document-creation", "Making a document", "When something is worth keeping as a document, or a document has to change."),
    authored("image-generation", "Making a picture", "When she draws a picture, or changes one."),
    authored("navigation", "Planning a journey", "When somebody plans how to get somewhere and when to leave."),
    authored("rain-report", "Rain report", "When somebody asks whether it will rain."),
    authored("video-generation", "Making a video clip", "When she makes a video clip."),
    ...(unit ? [
      learned("check-trail-before-hike", "When the hikers settle on a walk, look at the trail and the last bus the evening before.", 12, 6, "holding"),
      learned("ferry-times-to-islands", "When somebody asks how to get to an island.", 3, 2, "new"),
      learned("split-shared-bill", null, 40, 4, "weakened"),
    ] : []),
  ], "kind,id"));
}
