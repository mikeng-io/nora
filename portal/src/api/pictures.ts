import { sampled } from "./demo";
import { samplePicture } from "./sample/pictures";

/** Where the bytes of a picture in custody are read, by the key the read gave for it. */
export const blobUrl = (key: string): string | null => (sampled ? samplePicture(key) : `/v1/files/blobs/${encodeURIComponent(key)}`);
