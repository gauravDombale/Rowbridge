import type { ErrorBody } from "@/lib/api";

/** An error with a message that can be shown as it is. */
export class CallError extends Error {
  constructor(
    message: string,
    readonly code: string,
  ) {
    super(message);
  }
}

function isErrorBody(body: unknown): body is ErrorBody {
  return typeof body === "object" && body !== null && "error" in body;
}

export function toCallError(body: unknown): CallError {
  if (isErrorBody(body)) return new CallError(body.error.message, body.error.code);
  // A proxy answered, or nothing did
  return new CallError("The server is not answering. Please try again in a moment.", "offline");
}

type Result<T> = { data?: T; error?: unknown };

/** The data of a finished API call, or a CallError. */
export async function call<T>(result: Promise<Result<T>>): Promise<T> {
  const { data, error } = await result.catch((): Result<T> => ({}));
  if (data === undefined) throw toCallError(error);
  return data;
}
