package org.hayden.search;

import org.hayden.search.api.ApiException;
import org.hayden.search.api.ErrorCode;
import org.hayden.search.api.SearchRequestBody;

import java.text.Normalizer;
import java.util.List;
import java.util.regex.Pattern;

/**
 * Public limits on a search request (public-search v1 §3.3). Pure: no I/O.
 * The ColPali row cap needs the embed, so the service checks it later.
 */
public final class RequestLimits {

    public static final Pattern UUID_V7 =
            Pattern.compile("^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$");
    public static final Pattern UUID_ANY =
            Pattern.compile("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$");
    private static final Pattern SPACE = Pattern.compile("[\\s\\p{Z}\\p{Cc}]+", Pattern.UNICODE_CHARACTER_CLASS);
    private static final Pattern FORMAT_CHARS = Pattern.compile("\\p{Cf}+");

    public static final List<String> MODES = List.of("auto", "text_only");

    /** A request that passed every static limit. */
    public record Validated(String requestId, String query, String kb, int topK, String mode, Long deadlineMs,
                            String accessTier) {
        public Validated(String requestId, String query, String kb, int topK, String mode, Long deadlineMs) {
            this(requestId, query, kb, topK, mode, deadlineMs, AccessPolicy.TIER_PUBLIC);
        }
    }

    private final List<String> allowedKbs;
    private final int queryMaxChars;
    private final int topKMax;
    private final int topKDefault;

    public RequestLimits(List<String> allowedKbs, int queryMaxChars, int topKMax, int topKDefault) {
        if (allowedKbs == null || allowedKbs.isEmpty()) throw new IllegalArgumentException("no public KB");
        this.allowedKbs = List.copyOf(allowedKbs);
        this.queryMaxChars = queryMaxChars;
        this.topKMax = topKMax;
        this.topKDefault = topKDefault;
    }

    /** NFKC, format characters removed, whitespace and controls collapsed to one space, trimmed. */
    public static String normalizeQuery(String q) {
        String n = Normalizer.normalize(q, Normalizer.Form.NFKC);
        n = FORMAT_CHARS.matcher(n).replaceAll("");
        return SPACE.matcher(n).replaceAll(" ").strip();
    }

    public Validated validate(SearchRequestBody r) {
        if (r.requestId() == null || !UUID_V7.matcher(r.requestId()).matches()) {
            throw new ApiException(ErrorCode.BAD_REQUEST, "request_id");
        }
        if (r.query() == null) throw new ApiException(ErrorCode.QUERY_EMPTY);
        String q = normalizeQuery(r.query());
        if (q.isEmpty()) throw new ApiException(ErrorCode.QUERY_EMPTY);
        if (q.codePointCount(0, q.length()) > queryMaxChars) throw new ApiException(ErrorCode.QUERY_TOO_LONG);

        String kb = r.kb() == null ? allowedKbs.get(0) : r.kb();
        if (!allowedKbs.contains(kb)) throw new ApiException(ErrorCode.KB_NOT_ALLOWED);

        int topK = r.topK() == null ? topKDefault : r.topK();
        if (topK < 1 || topK > topKMax) throw new ApiException(ErrorCode.TOP_K_OUT_OF_RANGE);

        String mode = r.mode() == null ? "auto" : r.mode();
        if (!MODES.contains(mode)) throw new ApiException(ErrorCode.MODE_NOT_ALLOWED);

        if (r.deadlineMs() != null && r.deadlineMs() <= 0) {
            throw new ApiException(ErrorCode.BAD_REQUEST, "deadline_ms");
        }
        String tier;
        if (r.accessTier() == null || r.accessTier().isBlank()) {
            tier = AccessPolicy.TIER_PUBLIC;
        } else {
            String t = r.accessTier().trim().toLowerCase(java.util.Locale.ROOT);
            if (!AccessPolicy.KNOWN_TIERS.contains(t)) {
                throw new ApiException(ErrorCode.BAD_REQUEST, "access_tier");
            }
            tier = t;
        }
        return new Validated(r.requestId(), q, kb, topK, mode, r.deadlineMs(), tier);
    }

    public String defaultKb() {
        return allowedKbs.get(0);
    }
}
