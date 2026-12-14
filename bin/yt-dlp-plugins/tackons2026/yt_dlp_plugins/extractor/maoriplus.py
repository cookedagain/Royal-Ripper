# MAORI+ extractor for yt-dlp - part of Royal Ripper, shipped with 1.3.1.
# Covers maoritelevision.com: the site was rebuilt as MAORI+ (a Next.js app platform). Show
# pages embed the whole episode list as brightcoveId fields in the Next.js
# flight data, and the old MaoriTV Brightcove account + player still serve
# those ids. Upstream MaoriTVIE greps a data-main-video-id attribute the new
# pages no longer have, so every show dies with "Unable to extract brightcove
# id". No credentials or downloaded video are bundled.

import re

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError


class MaoriPlusIE(InfoExtractor):
    IE_NAME = 'maoriplus'
    _VALID_URL = (
        r'https?://(?:www\.)?maoritelevision\.com/shows/(?P<id>[a-z0-9-]+)/?(?:[?#].*)?$')
    _BC_URL_TEMPLATE = ('https://players.brightcove.net/1614493167001/'
                        'HJlhIQhQf_default/index.html?videoId=%s')
    _TESTS = [{
        'url': 'https://www.maoritelevision.com/shows/ahikaroa',
        'only_matching': True,
    }]

    def _real_extract(self, url):
        slug = self._match_id(url)
        webpage = self._download_webpage(url, slug, 'Downloading show page')
        ids = []
        for m in re.finditer(r'brightcoveId\\?":\\?"(\d{10,15})', webpage):
            if m.group(1) not in ids:
                ids.append(m.group(1))
        if not ids:
            raise ExtractorError('No MAORI+ videos on this show page', expected=True)
        entries = [self.url_result(self._BC_URL_TEMPLATE % vid, 'BrightcoveNew', vid)
                   for vid in ids]
        return self.playlist_result(entries, slug,
                                    self._og_search_title(webpage, default=slug))
