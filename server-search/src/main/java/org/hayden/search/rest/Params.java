package org.hayden.search.rest;

import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;

/** Path and query parameter parsing with contract errors (no framework 400/404 pages). */
final class Params {

    private Params() {
    }

    /** A page path segment: 1..100000, else 404 not_found (no such resource). */
    static int page(String s) {
        try {
            int p = Integer.parseInt(s);
            if (p >= 1 && p <= 100_000) return p;
        } catch (NumberFormatException ignored) {
            // falls through
        }
        throw new ApiException(ErrorCode.NOT_FOUND);
    }

    static Integer optionalInt(String s) {
        if (s == null) return null;
        try {
            return Integer.parseInt(s);
        } catch (NumberFormatException e) {
            throw new ApiException(ErrorCode.BAD_REQUEST, "w");
        }
    }
}
