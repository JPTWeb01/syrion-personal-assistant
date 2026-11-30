/** A refusal from the runtime or the relay. `code` is the server's `{"error": code}`. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
  ) {
    super(code);
    this.name = "ApiError";
  }
}
