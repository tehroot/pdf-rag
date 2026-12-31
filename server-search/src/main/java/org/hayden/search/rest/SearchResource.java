package org.hayden.search.rest;

import io.smallrye.common.annotation.Blocking;
import jakarta.inject.Inject;
import jakarta.ws.rs.Consumes;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.core.Context;
import jakarta.ws.rs.core.HttpHeaders;
import jakarta.ws.rs.core.MediaType;
import org.hayden.search.GeoRegionMapper;
import org.hayden.search.PublicSearchService;
import org.hayden.search.api.SearchResponseBody;

/** {@code POST /v1/search} (contract operation {@code search}). */
@Path("/v1/search")
public class SearchResource {

    @Inject
    PublicSearchService service;

    @POST
    @Blocking
    @Consumes(MediaType.APPLICATION_JSON)
    @Produces(MediaType.APPLICATION_JSON)
    public SearchResponseBody search(byte[] body, @Context HttpHeaders headers) {
        return service.search(body, extractOrigin(headers));
    }

    static GeoRegionMapper.RawOrigin extractOrigin(HttpHeaders headers) {
        if (headers == null) {
            return GeoRegionMapper.RawOrigin.EMPTY;
        }
        String country = firstHeader(headers, "CloudFront-Viewer-Country", "X-Client-Country", "CF-IPCountry");
        String region = firstHeader(headers, "CloudFront-Viewer-Country-Region", "X-Client-Region");
        String city = firstHeader(headers, "CloudFront-Viewer-City", "X-Client-City");
        String ip = firstHeader(headers, "X-Client-Ip", "X-Forwarded-For", "X-Real-IP");
        return new GeoRegionMapper.RawOrigin(country, region, city, ip);
    }

    private static String firstHeader(HttpHeaders headers, String... names) {
        for (String name : names) {
            String val = headers.getHeaderString(name);
            if (val != null && !val.isBlank()) {
                return val.trim();
            }
        }
        return null;
    }
}
