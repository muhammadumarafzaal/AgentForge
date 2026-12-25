import { request } from "./api";

/** Save what a path of the API returns as a file. */
export async function download(path: string, fileName: string) {
  const response = await request(path);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.click();
  URL.revokeObjectURL(url);
}
