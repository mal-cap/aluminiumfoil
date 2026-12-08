/**
 * Where the app is mounted: '' at the root of its host, or a prefix such as '/ownfoil'
 * behind a reverse proxy. Read from the <meta name="base-path"> base.html renders.
 */
const BASE_PATH = (document.querySelector('meta[name="base-path"]') || {}).content || '';

/**
 * A path on this app, e.g. '/api/graphql' or a media url the API returned, as the URL to
 * request from the page. The API gives paths relative to the app's root, the way shop
 * clients join them onto the address they were given; anything else (an absolute or
 * protocol-relative URL, a relative path, null) is returned untouched.
 */
function appUrl(path) {
    if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) return path;
    return BASE_PATH + path;
}
