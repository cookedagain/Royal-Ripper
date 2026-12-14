# News24 extractor for yt-dlp - part of Royal Ripper, shipped with 1.3.1.
# Covers news24.com.au: Sky News Australia rebranded to news24.com.au (July 2026): /video/ pages now
# 302 to news24.com.au and carry a newscorpau avpVideoOptions blob holding
# "<brightcove account>-<video id>" instead of the old embedcode= JS var. The
# account's default player still serves the streams, so hand the pair to
# BrightcoveNew. Upstream SkyNewsAUIE dies with "Unable to extract embedcode".
# No credentials or downloaded video are bundled.

import re

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError


class News24IE(InfoExtractor):
    IE_NAME = 'news24'
    _VALID_URL = (
        r'https?://(?:www\.)?(?:skynews\.com\.au|news24\.com\.au)'
        r'/[a-z0-9/-]+/video/(?P<id>[a-z0-9]{6,40})(?:[?#].*)?$')
    _TESTS = [{
        'url': 'https://www.skynews.com.au/australia-news/news24-sky-news-australia-announces-rebrand-date-and-details/video/e3cf9a6b85cdf0b1a9a3604032d2590e',
        'only_matching': True,
    }, {
        'url': 'https://www.news24.com.au/opinion/labor-out-of-touch-with-mainstream-australia/video/bb230f66aa9a9dae5ca8593cdee65524',
        'only_matching': True,
    }]

    def _real_extract(self, url):
        display_id = self._match_id(url)
        webpage = self._download_webpage(url, display_id, 'Downloading video page')
        m = re.search(r"avpVideoOptions\['(\d{9,14})-(\d{9,16})'\]", webpage)
        if not m:
            raise ExtractorError('No News24 video config on this page', expected=True)
        account_id, video_id = m.group(1), m.group(2)
        return self.url_result(
            'https://players.brightcove.net/%s/default_default/index.html?videoId=%s'
            % (account_id, video_id),
            'BrightcoveNew', video_id)
