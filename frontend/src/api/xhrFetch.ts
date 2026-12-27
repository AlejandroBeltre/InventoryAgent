/** The answer to an XMLHttpRequest as a fetch Response. fetch cannot report how much of a file was sent. */
export function xhrFetch(input: string, init: RequestInit, onProgress: (fraction: number) => void): Promise<Response> {
  return new Promise((resolve, reject) => {
    const { signal } = init;
    const aborted = (): void => {
      reject(new DOMException("The upload was cancelled.", "AbortError"));
    };
    if (signal?.aborted === true) {
      aborted();
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open(init.method ?? "GET", input);
    new Headers(init.headers).forEach((value, name) => {
      xhr.setRequestHeader(name, value);
    });
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(event.loaded / event.total);
      }
    };
    xhr.onload = () => {
      const headers = new Headers();
      for (const line of xhr.getAllResponseHeaders().split("\r\n")) {
        const colon = line.indexOf(":");
        if (colon > 0) {
          headers.append(line.slice(0, colon), line.slice(colon + 1).trim());
        }
      }
      resolve(new Response(xhr.status === 204 ? null : xhr.responseText, { status: xhr.status, headers }));
    };
    xhr.onerror = () => {
      reject(new TypeError("The upload failed."));
    };
    xhr.onabort = aborted;
    signal?.addEventListener("abort", () => {
      xhr.abort();
    }, { once: true });
    xhr.send(init.body as XMLHttpRequestBodyInit);
  });
}
