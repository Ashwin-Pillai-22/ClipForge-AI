import { ApiError } from "./api";

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.hint ? `${error.message} ${error.hint}` : error.message;
  }
  if (error instanceof Error) return error.message;
  return "An unexpected error occurred.";
}

export function errorDetail(error: unknown): string | undefined {
  if (error instanceof ApiError && error.hint) return error.hint;
  return undefined;
}
