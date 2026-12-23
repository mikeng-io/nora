import { sampled } from "./demo";
import { samplePhoto } from "./sample/photos";
import { samplePicture } from "./sample/pictures";

/** Where the bytes of a picture or film in custody are read, by the key the read gave for it. */
export const blobUrl = (key: string): string | null => (sampled ? samplePicture(key) ?? samplePhoto(key) : `/v1/files/blobs/${encodeURIComponent(key)}`);
