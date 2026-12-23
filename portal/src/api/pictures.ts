import { sampled } from "./demo";
import { sampleFile } from "./sample/files";
import { samplePicture } from "./sample/pictures";

/** Where the bytes of a picture or a file in custody are read, by the key the read gave for it. */
export const blobUrl = (key: string): string | null => (sampled ? samplePicture(key) ?? sampleFile(key) : `/v1/files/blobs/${encodeURIComponent(key)}`);
