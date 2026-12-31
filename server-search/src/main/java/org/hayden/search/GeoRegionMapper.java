package org.hayden.search;

import jakarta.annotation.PostConstruct;
import jakarta.enterprise.context.ApplicationScoped;
import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import java.io.BufferedReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;

/**
 * Maps client origin metadata (CloudFront viewer geo headers, explicit request fields,
 * or optional local IPv4 range CSV) into normalized country, subdivision/region, city,
 * and macro geographic region for query audit logs.
 */
@ApplicationScoped
public class GeoRegionMapper {

    private static final Logger LOG = Logger.getLogger(GeoRegionMapper.class);

    @ConfigProperty(name = "search.geo.ip-csv")
    Optional<String> ipCsvPath = Optional.empty();

    private volatile IpTable ipTable = IpTable.EMPTY;

    /** Raw caller origin fields from headers and/or request body. */
    public record RawOrigin(String country, String region, String city, String ip) {
        public static final RawOrigin EMPTY = new RawOrigin(null, null, null, null);
    }

    /** Normalized geographic origin for audit records. */
    public record ResolvedOrigin(String country, String countryName, String region, String city, String geoRegion) {
    }

    @PostConstruct
    void init() {
        String p = ipCsvPath == null ? "" : ipCsvPath.orElse("").trim();
        if (p.isEmpty()) {
            ipTable = IpTable.EMPTY;
            return;
        }
        loadIpCsv(Path.of(p));
    }

    /** Package-private loader for tests and startup. */
    void loadIpCsv(Path path) {
        if (!Files.exists(path)) {
            LOG.warnf("geo IP CSV not found at %s; IP fallback disabled", path);
            ipTable = IpTable.EMPTY;
            return;
        }
        try (BufferedReader br = Files.newBufferedReader(path, StandardCharsets.UTF_8)) {
            List<IpRange> ranges = new ArrayList<>();
            String line;
            while ((line = br.readLine()) != null) {
                String trimmed = line.trim();
                if (trimmed.isEmpty() || trimmed.startsWith("#")) continue;
                String[] parts = trimmed.split(",", -1);
                if (parts.length < 3) continue;
                long start = parseIpv4(unquote(parts[0]));
                long end = parseIpv4(unquote(parts[1]));
                String cc = normalizeCountryCode(unquote(parts[2]));
                if (start < 0 || end < start || cc == null) continue;
                String reg = parts.length > 3 ? cleanText(unquote(parts[3])) : null;
                String city = parts.length > 4 ? cleanText(unquote(parts[4])) : null;
                ranges.add(new IpRange(start, end, cc, reg, city));
            }
            ranges.sort((a, b) -> Long.compare(a.start, b.start));
            ipTable = new IpTable(ranges);
            LOG.infof("loaded %d IPv4 geo ranges from %s", ranges.size(), path);
        } catch (Exception e) {
            LOG.errorf(e, "failed to load geo IP CSV %s; IP fallback disabled", path);
            ipTable = IpTable.EMPTY;
        }
    }

    /** Merge body origin (higher precedence) and header origin, then enrich with country/macro-region. */
    public ResolvedOrigin resolve(RawOrigin body, RawOrigin headers) {
        RawOrigin b = body == null ? RawOrigin.EMPTY : body;
        RawOrigin h = headers == null ? RawOrigin.EMPTY : headers;

        String country = firstNonNull(normalizeCountryCode(b.country()), normalizeCountryCode(h.country()));
        String region = firstNonNull(cleanText(b.region()), cleanText(h.region()));
        String city = firstNonNull(cleanText(b.city()), cleanText(h.city()));
        String ip = firstNonNull(firstIp(b.ip()), firstIp(h.ip()));

        if (country == null && ip != null) {
            long ipv4 = parseIpv4(ip);
            if (ipv4 >= 0) {
                if (isPrivateIpv4(ipv4)) {
                    return new ResolvedOrigin("LOCAL", "Private Network", region, city, "Private Network");
                }
                IpRange hit = ipTable.lookup(ipv4);
                if (hit != null) {
                    country = hit.country;
                    if (region == null) region = hit.region;
                    if (city == null) city = hit.city;
                }
            } else if (ip.equals("::1") || ip.startsWith("fc") || ip.startsWith("fd") || ip.startsWith("fe80")) {
                return new ResolvedOrigin("LOCAL", "Private Network", region, city, "Private Network");
            }
        }

        if (country == null) {
            return new ResolvedOrigin("UNKNOWN", "Unknown", region, city, "Unknown");
        }
        String name = countryName(country);
        String macro = macroRegion(country);
        return new ResolvedOrigin(country, name, region, city, macro);
    }

    public static String countryName(String iso2) {
        if (iso2 == null || iso2.isBlank() || "UNKNOWN".equals(iso2)) return "Unknown";
        if ("LOCAL".equals(iso2)) return "Private Network";
        String display = new Locale("", iso2).getDisplayCountry(Locale.ENGLISH);
        return (display == null || display.isBlank()) ? iso2 : display;
    }

    public static String macroRegion(String iso2) {
        if (iso2 == null) return "Unknown";
        return MACRO_REGIONS.getOrDefault(iso2.toUpperCase(Locale.ROOT), "Other");
    }

    static String normalizeCountryCode(String raw) {
        if (raw == null) return null;
        String s = raw.trim().toUpperCase(Locale.ROOT);
        if (s.length() == 2 && Character.isLetter(s.charAt(0)) && Character.isLetter(s.charAt(1))) {
            return s;
        }
        return null;
    }

    static String firstIp(String raw) {
        if (raw == null || raw.isBlank()) return null;
        int comma = raw.indexOf(',');
        String first = (comma >= 0 ? raw.substring(0, comma) : raw).trim();
        return first.isEmpty() ? null : first;
    }

    static long parseIpv4(String ip) {
        if (ip == null || ip.isEmpty()) return -1;
        String[] parts = ip.split("\\.");
        if (parts.length != 4) return -1;
        long v = 0;
        for (String p : parts) {
            if (p.isEmpty() || p.length() > 3) return -1;
            int octet;
            try {
                octet = Integer.parseInt(p);
            } catch (NumberFormatException e) {
                return -1;
            }
            if (octet < 0 || octet > 255) return -1;
            v = (v << 8) | octet;
        }
        return v;
    }

    static boolean isPrivateIpv4(long ip) {
        long b0 = (ip >>> 24) & 0xFF;
        long b1 = (ip >>> 16) & 0xFF;
        return b0 == 10
                || b0 == 127
                || (b0 == 172 && b1 >= 16 && b1 <= 31)
                || (b0 == 192 && b1 == 168)
                || (b0 == 169 && b1 == 254)
                || (b0 == 100 && b1 >= 64 && b1 <= 127);
    }

    private static String cleanText(String s) {
        if (s == null) return null;
        String t = s.trim();
        if (t.isEmpty()) return null;
        return t.length() > 64 ? t.substring(0, 64) : t;
    }

    private static String unquote(String s) {
        String t = s.trim();
        if (t.length() >= 2 && t.startsWith("\"") && t.endsWith("\"")) {
            return t.substring(1, t.length() - 1);
        }
        return t;
    }

    private static String firstNonNull(String a, String b) {
        return a != null ? a : b;
    }

    private record IpRange(long start, long end, String country, String region, String city) {
    }

    private static final class IpTable {
        static final IpTable EMPTY = new IpTable(List.of());
        private final long[] starts;
        private final IpRange[] ranges;

        IpTable(List<IpRange> sorted) {
            this.starts = new long[sorted.size()];
            this.ranges = new IpRange[sorted.size()];
            for (int i = 0; i < sorted.size(); i++) {
                IpRange r = sorted.get(i);
                this.starts[i] = r.start;
                this.ranges[i] = r;
            }
        }

        IpRange lookup(long ip) {
            if (starts.length == 0) return null;
            int idx = Arrays.binarySearch(starts, ip);
            if (idx < 0) idx = -idx - 2;
            if (idx < 0 || idx >= ranges.length) return null;
            IpRange r = ranges[idx];
            return (ip >= r.start && ip <= r.end) ? r : null;
        }
    }

    private static final Map<String, String> MACRO_REGIONS = Map.ofEntries(
            // North America
            Map.entry("US", "North America"), Map.entry("CA", "North America"), Map.entry("MX", "North America"),
            Map.entry("GL", "North America"), Map.entry("BM", "North America"),
            // South & Central America
            Map.entry("BR", "South America"), Map.entry("AR", "South America"), Map.entry("CL", "South America"),
            Map.entry("CO", "South America"), Map.entry("PE", "South America"), Map.entry("VE", "South America"),
            Map.entry("EC", "South America"), Map.entry("UY", "South America"), Map.entry("PY", "South America"),
            Map.entry("BO", "South America"),
            // Western & Northern Europe
            Map.entry("GB", "Western Europe"), Map.entry("IE", "Western Europe"), Map.entry("FR", "Western Europe"),
            Map.entry("DE", "Western Europe"), Map.entry("NL", "Western Europe"), Map.entry("BE", "Western Europe"),
            Map.entry("LU", "Western Europe"), Map.entry("CH", "Western Europe"), Map.entry("AT", "Western Europe"),
            Map.entry("ES", "Western Europe"), Map.entry("PT", "Western Europe"), Map.entry("IT", "Western Europe"),
            Map.entry("SE", "Western Europe"), Map.entry("NO", "Western Europe"), Map.entry("DK", "Western Europe"),
            Map.entry("FI", "Western Europe"), Map.entry("IS", "Western Europe"), Map.entry("GR", "Western Europe"),
            // Eastern Europe
            Map.entry("PL", "Eastern Europe"), Map.entry("CZ", "Eastern Europe"), Map.entry("SK", "Eastern Europe"),
            Map.entry("HU", "Eastern Europe"), Map.entry("RO", "Eastern Europe"), Map.entry("BG", "Eastern Europe"),
            Map.entry("UA", "Eastern Europe"), Map.entry("BY", "Eastern Europe"), Map.entry("RU", "Eastern Europe"),
            Map.entry("EE", "Eastern Europe"), Map.entry("LV", "Eastern Europe"), Map.entry("LT", "Eastern Europe"),
            Map.entry("RS", "Eastern Europe"), Map.entry("HR", "Eastern Europe"), Map.entry("SI", "Eastern Europe"),
            Map.entry("MD", "Eastern Europe"),
            // East Asia
            Map.entry("CN", "East Asia"), Map.entry("HK", "East Asia"), Map.entry("MO", "East Asia"),
            Map.entry("TW", "East Asia"), Map.entry("JP", "East Asia"), Map.entry("KR", "East Asia"),
            Map.entry("KP", "East Asia"), Map.entry("MN", "East Asia"),
            // Southeast Asia
            Map.entry("SG", "Southeast Asia"), Map.entry("MY", "Southeast Asia"), Map.entry("TH", "Southeast Asia"),
            Map.entry("VN", "Southeast Asia"), Map.entry("PH", "Southeast Asia"), Map.entry("ID", "Southeast Asia"),
            Map.entry("MM", "Southeast Asia"), Map.entry("KH", "Southeast Asia"), Map.entry("LA", "Southeast Asia"),
            // South Asia
            Map.entry("IN", "South Asia"), Map.entry("PK", "South Asia"), Map.entry("BD", "South Asia"),
            Map.entry("LK", "South Asia"), Map.entry("NP", "South Asia"), Map.entry("AF", "South Asia"),
            // Central Asia
            Map.entry("KZ", "Central Asia"), Map.entry("UZ", "Central Asia"), Map.entry("TM", "Central Asia"),
            Map.entry("KG", "Central Asia"), Map.entry("TJ", "Central Asia"),
            // Middle East
            Map.entry("IL", "Middle East"), Map.entry("TR", "Middle East"), Map.entry("IR", "Middle East"),
            Map.entry("IQ", "Middle East"), Map.entry("SA", "Middle East"), Map.entry("AE", "Middle East"),
            Map.entry("QA", "Middle East"), Map.entry("KW", "Middle East"), Map.entry("OM", "Middle East"),
            Map.entry("BH", "Middle East"), Map.entry("JO", "Middle East"), Map.entry("LB", "Middle East"),
            Map.entry("SY", "Middle East"), Map.entry("YE", "Middle East"), Map.entry("EG", "Middle East"),
            // Oceania
            Map.entry("AU", "Oceania"), Map.entry("NZ", "Oceania"),
            // Africa
            Map.entry("ZA", "Africa"), Map.entry("NG", "Africa"), Map.entry("KE", "Africa"),
            Map.entry("MA", "Africa"), Map.entry("DZ", "Africa"), Map.entry("TN", "Africa"),
            Map.entry("ET", "Africa"), Map.entry("GH", "Africa")
    );
}
