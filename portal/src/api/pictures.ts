import { sampled } from "./demo";
import { sampleFile } from "./sample/files";
import { samplePhoto } from "./sample/photos";
import { samplePicture } from "./sample/pictures";

/** Where the bytes of a picture, a film or a file in custody are read, by the key the read gave for it. */
export const blobUrl = (key: string): string | null => (sampled ? samplePicture(key) ?? samplePhoto(key) ?? sampleFile(key) : `/v1/files/blobs/${encodeURIComponent(key)}`);
