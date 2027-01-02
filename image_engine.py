"""Image Intelligence Engine V4 Ultimate
Generates professional Binance Square trading images using Pillow.

Every image is unique, mobile-optimized, and contains:
- Trading chart background
- Coin data (symbol, price, change)
- Market analysis (volume, score)
- Trade setup (entry, targets, stop)
- Reasons to trade
- Confidence score, risk level
- Anti-duplication via hash tracking
"""

import base64
import hashlib
import json
import logging
import os
import random
import re
import time
import tempfile
import uuid
from dataclasses import dataclass
from io import BytesIO
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import json
import urllib.request
import urllib.error
from urllib.parse import quote
from PIL import Image, ImageDraw, ImageFont
from layer1.media_ticket_polling import MediaTicketPollResult

LOGGER = logging.getLogger("agent.image_engine")
MAX_DECODED_IMAGE_PIXELS = 16_777_216


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Presigned upload/API requests must not silently change their destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_without_redirect(request, *, timeout: int):
    opener = urllib.request.build_opener(_NoRedirectHandler)
    return opener.open(request, timeout=timeout)


def _read_limited_response(response, *, max_bytes: int) -> bytes:
    """Read an HTTP response with a strict allocation bound."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError("response size limit must be a positive integer")
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError(f"response body exceeds the {max_bytes}-byte limit")
    return body


# Color palette (institutional dark mode)
COLORS = {
    "bg_dark": (13, 17, 23),       # GitHub dark bg
    "bg_card": (22, 27, 34),       # Card background
    "bg_chart": (10, 14, 20),      # Chart area
    "green": (0, 200, 83),          # Bullish green
    "green_dim": (0, 150, 60),      # Dim green
    "red": (234, 60, 83),           # Bearish red
    "red_dim": (180, 40, 60),       # Dim red
    "white": (236, 239, 244),
    "gray": (120, 130, 140),
    "gray_dim": (60, 65, 75),
    "accent_blue": (56, 139, 253),
    "accent_purple": (188, 100, 255),
    "accent_yellow": (255, 210, 60),
    "accent_orange": (255, 150, 50),
    "border": (38, 44, 54),
    "text_dim": (100, 110, 120),
}



@dataclass(frozen=True)
class CloudflareImageArtifact:
    path: Path
    model: str
    content_hash: str
    byte_length: int
    width: int
    height: int
    format: str
    request_id: str
    generated_at: str


def should_generate_image(*, dry_run: bool) -> bool:
    """Avoid paid/external image inference when the pipeline is in dry-run mode."""
    if not isinstance(dry_run, bool):
        raise TypeError("dry_run must be a boolean")
    return not dry_run


def should_upload_image(*, dry_run: bool, image_path: str | Path | None) -> bool:
    """Prevent external media side effects during dry-run and when no image exists."""
    if not isinstance(dry_run, bool):
        raise TypeError("dry_run must be a boolean")
    return not dry_run and image_path is not None and bool(str(image_path).strip())


class CloudflareWorkersAIImageGenerator:
    """Direct, bounded Workers AI FLUX.2 [klein] 4B image inference."""

    DEFAULT_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
    API_BASE = "https://api.cloudflare.com/client/v4/accounts"

    def __init__(
        self,
        api_token: Optional[str] = None,
        account_id: Optional[str] = None,
        *,
        model_id: str = DEFAULT_MODEL,
        timeout_seconds: int = 90,
        opener=None,
    ):
        self.api_token = api_token if api_token is not None else os.getenv("CLOUDFLARE_API_TOKEN", "")
        self.account_id = account_id if account_id is not None else os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
        if not isinstance(model_id, str) or model_id != self.DEFAULT_MODEL:
            raise ValueError("Workers AI model must be the verified FLUX.2 klein 4B identifier")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 180:
            raise ValueError("Workers AI timeout must be between 1 and 180 seconds")
        self.model_id = model_id
        self.timeout_seconds = timeout_seconds
        # Cloudflare credentials are bearer secrets. Never allow urllib's default
        # redirect handler to forward the Authorization header to a new origin.
        self._opener = opener if opener is not None else _open_without_redirect

    @staticmethod
    def _response_header(response, name: str) -> str:
        headers = getattr(response, "headers", {}) or {}
        if hasattr(headers, "get"):
            value = headers.get(name)
            if value is not None:
                return str(value)
            for key, item in headers.items():
                if str(key).casefold() == name.casefold():
                    return str(item)
        return ""

    @staticmethod
    def _multipart(fields: Dict[str, str]) -> tuple[bytes, str]:
        boundary = "----binance-agent-" + uuid.uuid4().hex
        chunks = []
        for name, value in fields.items():
            chunks.extend([
                f"--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii"),
                value.encode("utf-8"),
                b"\r\n",
            ])
        chunks.append(f"--{boundary}--\r\n".encode("ascii"))
        return b"".join(chunks), "multipart/form-data; boundary=" + boundary

    def generate(
        self,
        prompt: str,
        output_path: Path | str,
        *,
        width: int = 1024,
        height: int = 1024,
    ) -> CloudflareImageArtifact:
        if not isinstance(self.api_token, str) or not self.api_token.strip() or not re.fullmatch(r"[a-f0-9]{32}", self.account_id or ""):
            raise ValueError("Cloudflare Workers AI credentials (API token and 32-character account ID) are required")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
            raise ValueError("image prompt must contain 1-4000 characters")
        if (isinstance(width, bool) or not isinstance(width, int)
                or isinstance(height, bool) or not isinstance(height, int)
                or not 256 <= width <= 1920 or not 256 <= height <= 1920):
            raise ValueError("image dimensions must be integers between 256 and 1920")
        target = Path(output_path)
        if target.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("image output path must use PNG, JPEG or WebP")
        body, content_type = self._multipart({
            "prompt": prompt.strip(), "width": str(width), "height": str(height),
        })
        url = (
            self.API_BASE + "/" + self.account_id + "/ai/run/"
            + quote(self.model_id, safe="@/-")
        )
        request = urllib.request.Request(
            url, data=body,
            headers={
                "Authorization": "Bearer " + self.api_token,
                "Content-Type": content_type,
                "Accept": "application/json, image/png",
            },
            method="POST",
        )
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                status = getattr(response, "status", 200)
                raw = response.read(20 * 1024 * 1024 + 1)
                response_type = self._response_header(response, "Content-Type").split(";", 1)[0].strip().lower()
                request_id = self._response_header(response, "cf-ray")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Workers AI inference failed with HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"Workers AI transport failed: {type(exc).__name__}") from None
        if status != 200:
            raise RuntimeError(f"Workers AI inference failed with HTTP {status}")
        if not raw or len(raw) > 20 * 1024 * 1024:
            raise ValueError("Workers AI returned empty or oversized image data")
        if response_type.startswith("image/"):
            image_bytes = raw
        else:
            try:
                decoded = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("Workers AI response is neither an image nor valid JSON") from None
            if not isinstance(decoded, dict) or decoded.get("success") is False:
                raise RuntimeError("Workers AI inference failed; provider returned an unsuccessful response")
            result = decoded.get("result", decoded)
            encoded = result.get("image") if isinstance(result, dict) else None
            if not isinstance(encoded, str) or not encoded.strip():
                raise ValueError("Workers AI response did not contain generated image bytes")
            if encoded.startswith("data:") and "," in encoded:
                encoded = encoded.split(",", 1)[1]
            try:
                image_bytes = base64.b64decode(encoded, validate=True)
            except (ValueError, base64.binascii.Error):
                raise ValueError("Workers AI image payload is not valid base64") from None
        actual_width = actual_height = 0
        image_format = ""
        pixel_count_exceeded = False
        dimensions_exceeded = False
        try:
            with Image.open(BytesIO(image_bytes)) as check:
                check_format = str(check.format or "").upper()
                if check_format not in {"PNG", "JPEG", "WEBP"}:
                    raise ValueError("unsupported generated image format")
                actual_width, actual_height = check.size
                pixel_count_exceeded = actual_width * actual_height > MAX_DECODED_IMAGE_PIXELS
                dimensions_exceeded = not (
                    256 <= actual_width <= 4096 and 256 <= actual_height <= 4096
                )
                if not pixel_count_exceeded and not dimensions_exceeded:
                    check.verify()
            if not pixel_count_exceeded and not dimensions_exceeded:
                with Image.open(BytesIO(image_bytes)) as image:
                    image_format = str(image.format or "").upper()
                    if image_format not in {"PNG", "JPEG", "WEBP"}:
                        raise ValueError("unsupported generated image format")
                    image.load()
                    if image.size != (actual_width, actual_height):
                        raise ValueError("image dimensions changed while decoding")
                    if image_format not in {"PNG", "JPEG", "WEBP"}:
                        raise ValueError("unsupported generated image format")
        except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise ValueError("Workers AI returned bytes that are not a valid, decodable image") from None
        if pixel_count_exceeded:
            raise ValueError("Workers AI image pixel count exceeds safe bounds")
        if dimensions_exceeded:
            raise ValueError("generated image dimensions are outside safe bounds")
        expected_format = {
            ".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP",
        }[target.suffix.lower()]
        if image_format != expected_format:
            raise ValueError("generated image format does not match output extension")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp-" + uuid.uuid4().hex)
        try:
            temporary.write_bytes(image_bytes)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return CloudflareImageArtifact(
            path=target, model=self.model_id,
            content_hash=hashlib.sha256(image_bytes).hexdigest(),
            byte_length=len(image_bytes), width=actual_width, height=actual_height,
            format=image_format, request_id=request_id,
            generated_at=datetime.now(timezone.utc).isoformat(),
        )


class ImageIntelligenceEngine:
    """Generate unique, professional trading images for Binance Square posts."""
    
    # Track generated images to prevent duplicates
    _prompt_history: List[str] = []
    _image_hash_history: set = set()
    
    def __init__(self, config=None):
        self.config = config
        self.fonts_dir = "/usr/share/fonts/truetype/liberation/"
        self._load_fonts()
        self.images_dir = Path("images")
        self.images_dir.mkdir(parents=True, exist_ok=True)
    
    def _load_fonts(self):
        """Load available fonts."""
        try:
            self.font_bold = ImageFont.truetype(self.fonts_dir + "LiberationSans-Bold.ttf", 42)
            self.font_bold_small = ImageFont.truetype(self.fonts_dir + "LiberationSans-Bold.ttf", 28)
            self.font_regular = ImageFont.truetype(self.fonts_dir + "LiberationSans-Regular.ttf", 24)
            self.font_small = ImageFont.truetype(self.fonts_dir + "LiberationSans-Regular.ttf", 18)
            self.font_tiny = ImageFont.truetype(self.fonts_dir + "LiberationSans-Regular.ttf", 14)
            self.font_mono = ImageFont.truetype(self.fonts_dir + "LiberationMono-Regular.ttf", 20)
            self.font_mono_bold = ImageFont.truetype(self.fonts_dir + "LiberationMono-Bold.ttf", 22)
            self.font_title = ImageFont.truetype(self.fonts_dir + "LiberationSans-Bold.ttf", 56)
            self.font_xl = ImageFont.truetype(self.fonts_dir + "LiberationSans-Bold.ttf", 72)
            self.font_watermark = ImageFont.truetype(self.fonts_dir + "LiberationSans-Regular.ttf", 11)
        except Exception:
            LOGGER.warning("Could not load fonts, using default")
            self.font_bold = ImageFont.load_default()
            self.font_regular = ImageFont.load_default()
            self.font_small = ImageFont.load_default()
            self.font_tiny = ImageFont.load_default()
            self.font_mono = ImageFont.load_default()
            self.font_mono_bold = ImageFont.load_default()
            self.font_title = ImageFont.load_default()
            self.font_xl = ImageFont.load_default()
            self.font_bold_small = ImageFont.load_default()
            self.font_watermark = ImageFont.load_default()
    
    def generate(
        self,
        coin: Dict[str, Any],
        analysis: Dict[str, Any],
        setup: Dict[str, str],
        v5_score_result: Optional[Dict[str, Any]] = None,
        force: bool = False,
    ) -> Optional[Path]:
        """Generate a unique professional trading image for a coin.
        
        Returns path to generated image, or None if duplicate/skip.
        """
        symbol = coin.get("symbol", "COIN")
        
        # Build content signature for duplication check
        content_sig = self._build_signature(coin, analysis, setup, v5_score_result)
        image_hash = hashlib.sha256(content_sig.encode()).hexdigest()[:16]
        
        # Anti-duplication check
        if image_hash in self._image_hash_history and not force:
            LOGGER.debug("Skipping duplicate image hash: %s for %s", image_hash, symbol)
            return None
        
        # Determine direction and colors
        change = float(coin.get("change_24h", 0) or 0)
        is_bullish = change >= 0
        primary_color = COLORS["green"] if is_bullish else COLORS["red"]
        dim_color = COLORS["green_dim"] if is_bullish else COLORS["red_dim"]
        
        # Determine headline from context
        headline = self._select_headline(coin, analysis, is_bullish)
        
        # Generate reasons
        reasons = self._generate_reasons(coin, analysis, v5_score_result)
        
        # Create the image
        img = self._render_image(
            symbol=symbol,
            price=float(coin.get("price", 0) or 0),
            change=change,
            turnover_ratio_pct=float(coin.get("turnover_ratio_pct", 0.0) or 0.0),
            market_cap=float(coin.get("market_cap", 0) or 0),
            headline=headline,
            reasons=reasons,
            setup=setup,
            is_bullish=is_bullish,
            primary_color=primary_color,
            dim_color=dim_color,
            v5_score=v5_score_result,
            narrative=analysis.get("category", "") if isinstance(analysis, dict) else "",
            coin_history=coin.get("history", []),
        )
        
        # Save the image
        ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
        filename = f"{symbol}_{ts}_{image_hash}.png"
        path = self.images_dir / filename
        img.save(path, "PNG", optimize=True)
        
        # Track
        self._image_hash_history.add(image_hash)
        self._prompt_history.append(f"{symbol}_{headline[:20]}")
        
        LOGGER.info("Image generated: %s (%s, %s)", path, headline, symbol)
        return path
    
    def _build_signature(self, coin, analysis, setup, v5_score) -> str:
        """Build unique content signature for anti-duplication."""
        parts = [
            coin.get("symbol", ""),
            str(coin.get("price", 0)),
            str(coin.get("change_24h", 0)),
            str(coin.get("turnover_ratio_pct", 0.0) or 0.0),
            str(setup.get("entry", "")),
            str(setup.get("target1", "")),
            str(setup.get("stop", "")),
            str(v5_score.get("final_score", 0) if v5_score else 0),
        ]
        return "|".join(parts)
    
    def _select_headline(self, coin: Dict[str, Any], analysis: Dict[str, Any], is_bullish: bool) -> str:
        """Select the best headline based on coin data and context."""
        change = abs(float(coin.get("change_24h", 0) or 0))
        turnover_pct = float(coin.get("turnover_ratio_pct", 0.0) or 0.0)
        announcement = coin.get("announcement_type", "") if isinstance(analysis, dict) else ""
        narrative = analysis.get("category", "") if isinstance(analysis, dict) else ""
        
        headlines = []
        
        if announcement == "new_listing":
            headlines = ["BINANCE LISTING", "NEW LISTING ALERT", "LISTING SPOTLIGHT"]
        elif announcement == "airdrop":
            headlines = ["AIRDROP ALERT", "EARN FREE TOKENS", "AIRDROP SEASON"]
        elif change >= 10:
            headlines = ["BREAKOUT ALERT", "EXPLOSIVE MOVE", "MEGA BREAKOUT", "BIG MOVE"]
        elif change >= 5:
            headlines = ["STRONG MOMENTUM", "TRENDING NOW", "BREAKOUT WATCH", "BULLISH SIGNAL"]
        elif change >= 3:
            headlines = ["GAINING TRACTION", "MOVING UP", "WATCH LIST"]
        elif turnover_pct >= 3:
            headlines = ["HIGH TURNOVER", "ACTIVE MARKET", "MARKET ACTIVITY"]
        elif turnover_pct >= 2:
            headlines = ["ELEVATED TURNOVER", "ACTIVE MARKET", "MARKET ACTIVITY"]
        elif narrative == "AI":
            headlines = ["AI NARRATIVE", "AI SEASON", "SMART MONEY AI"]
        elif narrative == "MEME":
            headlines = ["MEME SEASON", "COMMUNITY POWER", "TRENDING MEME"]
        elif not is_bullish:
            headlines = ["DISCOUNT ZONE", "OVERSOLD WATCH", "BOUNCE SETUP"]
        else:
            headlines = ["HOT TREND", "WATCHLIST", "NEXT MOVE"]
        
        return random.choice(headlines)
    
    def _generate_reasons(self, coin, analysis, v5_score) -> List[str]:
        """Generate 3-5 data-driven reasons for the trade."""
        reasons = []
        change = float(coin.get("change_24h", 0) or 0)
        turnover_pct = float(coin.get("turnover_ratio_pct", 0.0) or 0.0)
        abs_change = abs(change)
        announcement = coin.get("announcement_type", "")
        narrative = analysis.get("category", "") if isinstance(analysis, dict) else ""
        
        # Reason 1: Price action
        if abs_change >= 10:
            reasons.append(f"Explosive {change:+.1f}% move with strong momentum")
        elif abs_change >= 5:
            reasons.append(f"Strong {change:+.1f}% price surge with conviction")
        elif abs_change >= 3:
            reasons.append(f"Trending with {change:+.1f}% positive price action")
        else:
            reasons.append("Price action is modest; reported turnover-to-market-cap percentage is separate context, not confirmation.")
        
        # Reason 2: 24h turnover ratio (not relative-volume surge)
        if turnover_pct >= 3:
            reasons.append(f"Reported 24h turnover is {turnover_pct:.2f}% of market capitalization; historical-volume baseline unavailable.")
        elif turnover_pct >= 2:
            reasons.append(f"Reported 24h turnover is {turnover_pct:.2f}% of market capitalization; this is not an average-volume multiple.")
        elif turnover_pct >= 1.5:
            reasons.append(f"Reported 24h turnover-to-market-cap ratio is {turnover_pct:.2f}%; order-book depth is not measured.")
        
        # Reason 3: Narrative
        if narrative:
            narrative_map = {
                "AI": "AI narrative gaining institutional traction",
                "MEME": "Strong community momentum in meme sector",
                "L1": "Layer 1 fundamentals driving adoption",
                "DeFi": "DeFi ecosystem expanding rapidly",
                "RWA": "Real World Assets narrative heating up",
                "BTC": "Bitcoin ecosystem strength",
            }
            reasons.append(narrative_map.get(narrative, f"{narrative} narrative gaining momentum"))
        
        # Reason 4: Announcement
        if announcement:
            ann_map = {
                "new_listing": "Fresh Binance listing - liquidity magnet",
                "airdrop": "Active airdrop campaign driving demand",
                "delisting": "Delisting news - high volatility event",
                "launchpool": "Binance Launchpool - staking rewards",
            }
            reasons.append(ann_map.get(announcement, "Binance announcement catalyst"))
        
        # Reason 5: Score
        if v5_score and v5_score.get("final_score", 0) > 70:
            reasons.append(f"Elite V5 score of {v5_score['final_score']:.0f}/100")
        elif v5_score and v5_score.get("hot_search_score", 0) > 5:
            reasons.append(f"High hot search score - trending on Binance")
        
        # Reason 6: Momentum
        if v5_score and v5_score.get("momentum_score", 0) >= 4:
            reasons.append("Strong momentum - potential breakout continuation")
        
        # Ensure 3-5 reasons
        if len(reasons) < 3:
            reasons.append("Market structure supporting further upside")
        if len(reasons) < 3:
            reasons.append("Technical indicators aligned bullishly")
        
        return reasons[:5]
    
    def _render_image(
        self,
        symbol: str,
        price: float,
        change: float,
        turnover_ratio_pct: float,
        market_cap: float,
        headline: str,
        reasons: List[str],
        setup: Dict[str, str],
        is_bullish: bool,
        primary_color: tuple,
        dim_color: tuple,
        v5_score: Optional[Dict[str, Any]] = None,
        narrative: str = "",
        coin_history: Optional[List[float]] = None,
    ) -> Image.Image:
        """Render the full trading image."""
        WIDTH, HEIGHT = 1080, 1350
        img = Image.new("RGB", (WIDTH, HEIGHT), COLORS["bg_dark"])
        draw = ImageDraw.Draw(img)
        
        # Colors
        red = COLORS["red"]
        green = COLORS["green"]
        white = COLORS["white"]
        gray = COLORS["gray"]
        gray_dim = COLORS["gray_dim"]
        border = COLORS["border"]
        bg_card = COLORS["bg_card"]
        bg_chart = COLORS["bg_chart"]
        text_dim = COLORS["text_dim"]
        
        # ---- TOP SECTION: Chart Visualization ----
        chart_top = 20
        chart_height = 320
        chart_bottom = chart_top + chart_height
        
        # Draw chart background
        draw.rectangle([20, chart_top, WIDTH - 20, chart_bottom], fill=bg_chart, outline=border)
        
        # A chart is only rendered when real price history is supplied.
        # Never fabricate a price series from the current price and percentage change.
        if coin_history and len(coin_history) >= 5:
            self._draw_candlestick_chart(
                draw, coin_history, 30, chart_top + 10,
                WIDTH - 60, chart_height - 20, is_bullish,
            )
            chart_label = "CHART ANALYSIS"
        else:
            chart_label = "VERIFIED PRICE HISTORY REQUIRED"
        draw.text((30, chart_top + 5), chart_label, fill=text_dim, font=self.font_tiny)
        
        # ---- MIDDLE SECTION: Coin Info ----
        mid_y = chart_bottom + 25
        
        # Headline ribbon
        headline_color = primary_color
        draw.rounded_rectangle([20, mid_y, WIDTH - 20, mid_y + 50], radius=6, fill=headline_color)
        
        # Center headline text
        h_text = f"  {headline}  "
        h_bbox = draw.textbbox((0, 0), h_text, font=self.font_bold)
        h_x = (WIDTH - (h_bbox[2] - h_bbox[0])) // 2
        draw.text((h_x, mid_y + 8), h_text, fill=COLORS["bg_dark"], font=self.font_bold)
        
        # Coin Symbol (big, centered)
        sym_y = mid_y + 60
        # Draw card bg
        draw.rounded_rectangle([20, sym_y, WIDTH - 20, sym_y + 85], radius=8, fill=bg_card, outline=border)
        
        symbol_text = f"${symbol}"
        color_text = f"{change:+.1f}%"
        price_text = f"${price:,.4f}" if price < 100 else f"${price:,.2f}"
        
        # Symbol (left)
        sym_bbox = draw.textbbox((0, 0), symbol_text, font=self.font_xl)
        draw.text((40, sym_y + 8), symbol_text, fill=white, font=self.font_xl)
        
        # Change % (right, colored)
        change_str = f"{change:+.1f}%"
        c_color = green if is_bullish else red
        c_bbox = draw.textbbox((0, 0), change_str, font=self.font_title)
        c_x = WIDTH - 40 - (c_bbox[2] - c_bbox[0])
        draw.text((c_x, sym_y + 5), change_str, fill=c_color, font=self.font_title)
        
        # Price (right, below change)
        p_bbox = draw.textbbox((0, 0), price_text, font=self.font_bold_small)
        p_x = WIDTH - 40 - (p_bbox[2] - p_bbox[0])
        draw.text((p_x, sym_y + 50), price_text, fill=gray, font=self.font_bold_small)
        
        # ---- DATA ROW: Volume, Market Cap, Score ----
        data_y = sym_y + 95
        draw.rounded_rectangle([20, data_y, WIDTH - 20, data_y + 60], radius=6, fill=bg_card, outline=border)
        
        # 24h turnover-to-market-cap percentage (not relative volume)
        draw.text((40, data_y + 8), "24H TURNOVER / MC", fill=text_dim, font=self.font_tiny)
        turnover_text = f"{turnover_ratio_pct:.2f}%"
        draw.text((40, data_y + 28), turnover_text, fill=white, font=self.font_bold_small)
        
        # Market Cap (center)
        if market_cap > 0:
            cap_str = f"${market_cap/1e9:.1f}B" if market_cap >= 1e9 else f"${market_cap/1e6:.1f}M"
            draw.text((WIDTH // 2 - 60, data_y + 8), "MARKET CAP", fill=text_dim, font=self.font_tiny)
            draw.text((WIDTH // 2 - 60, data_y + 28), cap_str, fill=white, font=self.font_bold_small)
        
        # V5 Score (right)
        if v5_score:
            score = v5_score.get("final_score", 0)
            draw.text((WIDTH - 180, data_y + 8), "V5 SCORE", fill=text_dim, font=self.font_tiny)
            score_color = green if score >= 70 else (COLORS["accent_yellow"] if score >= 40 else red)
            draw.text((WIDTH - 180, data_y + 28), f"{score:.0f}/100", fill=score_color, font=self.font_mono_bold)
        
        # ---- NARRATIVE TAG ----
        narr_y = data_y + 70
        if narrative:
            draw.rounded_rectangle([20, narr_y, 20 + len(narrative) * 16 + 30, narr_y + 36], radius=16, fill=dim_color, outline=primary_color)
            draw.text((35, narr_y + 6), f"  {narrative}  ", fill=COLORS["bg_dark"], font=self.font_small)
        else:
            narr_y -= 10
        
        # ---- REASONS SECTION ----
        reason_y = narr_y + 45
        draw.text((30, reason_y), "WHY TRADE?", fill=green if is_bullish else red, font=self.font_bold)
        
        r_y = reason_y + 35
        for i, reason in enumerate(reasons[:4]):
            bullet = "▸" if is_bullish else "▹"
            draw.text((35, r_y), bullet, fill=primary_color, font=self.font_regular)
            draw.text((60, r_y), reason, fill=white, font=self.font_small)
            r_y += 30
        
        # ---- TRADE SETUP SECTION (right side) ----
        setup_x = WIDTH - 340
        setup_y = narr_y + 45
        
        # Draw setup card
        draw.rounded_rectangle([setup_x, setup_y, WIDTH - 20, setup_y + 220], radius=8, fill=bg_card, outline=border)
        
        draw.text((setup_x + 15, setup_y + 8), "TRADE SETUP", fill=primary_color, font=self.font_bold_small)
        
        entries = [
            ("ENTRY", f"${setup.get('entry', '?')}", white),
            ("TP1", f"${setup.get('target1', '?')}", green),
            ("TP2", f"${setup.get('target2', '?')}", green),
            ("STOP", f"${setup.get('stop', '?')}", red),
        ]
        
        s_y = setup_y + 45
        for label, value, color in entries:
            draw.text((setup_x + 15, s_y), label, fill=text_dim, font=self.font_tiny)
            draw.text((setup_x + 15, s_y + 18), value, fill=color, font=self.font_mono_bold)
            s_y += 45
        
        # ---- RISK LEVEL (bottom) ----
        risk_y = HEIGHT - 70
        draw.rounded_rectangle([20, risk_y, WIDTH - 20, HEIGHT - 10], radius=6, fill=bg_card, outline=border)
        
        risk_level = "HIGH" if (v5_score and v5_score.get("risk_penalty", 0) > 5) else ("MEDIUM" if (v5_score and v5_score.get("risk_penalty", 0) > 2) else "LOW")
        risk_color = red if risk_level == "HIGH" else (COLORS["accent_yellow"] if risk_level == "MEDIUM" else green)
        
        confidence = "LOW" if (v5_score and v5_score.get("emergency_override")) else ("MEDIUM" if (v5_score and v5_score.get("final_score", 0) < 60) else "HIGH")
        conf_color = green if confidence == "HIGH" else (COLORS["accent_yellow"] if confidence == "MEDIUM" else red)
        
        # Risk left
        draw.text((40, risk_y + 8), "RISK LEVEL", fill=text_dim, font=self.font_tiny)
        draw.text((40, risk_y + 25), risk_level, fill=risk_color, font=self.font_bold_small)
        
        # Confidence center
        draw.text((WIDTH // 2 - 60, risk_y + 8), "CONFIDENCE", fill=text_dim, font=self.font_tiny)
        conf_pct = v5_score.get("final_score", 50) if v5_score else 50
        draw.text((WIDTH // 2 - 60, risk_y + 25), f"{conf_pct:.0f}%", fill=conf_color, font=self.font_bold_small)
        
        # Narrative right
        if narrative:
            draw.text((WIDTH - 200, risk_y + 8), "NARRATIVE", fill=text_dim, font=self.font_tiny)
            draw.text((WIDTH - 200, risk_y + 25), narrative, fill=primary_color, font=self.font_bold_small)
        
        # ---- WATERMARK ----
        draw.text((WIDTH - 150, HEIGHT - 28), "CREATOR AGENT V5", fill=gray_dim, font=self.font_watermark)
        
        return img
    
    def _draw_candlestick_chart(self, draw, prices, x_start, y_start, width, height, is_bullish):
        """Draw a simplified candlestick chart from price history."""
        if not prices or len(prices) < 2:
            return
        
        n = len(prices)
        min_p = min(prices)
        max_p = max(prices)
        price_range = max_p - min_p if max_p != min_p else 1
        
        candle_width = max(4, (width - (n - 1) * 2) // n)
        spacing = (width - candle_width * n) // (n - 1) if n > 1 else 0
        
        green = COLORS["green"]
        red = COLORS["red"]
        
        for i in range(n - 1):
            p1 = prices[i]
            p2 = prices[i + 1]
            
            x1 = x_start + i * (candle_width + spacing)
            x2 = x_start + (i + 1) * (candle_width + spacing)
            
            y1 = y_start + height - int((p1 - min_p) / price_range * height * 0.9) - int(height * 0.05)
            y2 = y_start + height - int((p2 - min_p) / price_range * height * 0.9) - int(height * 0.05)
            
            color = green if p2 >= p1 else red
            
            # Draw line connecting candles
            draw.line([(x1 + candle_width // 2, y1), (x2 + candle_width // 2, y2)], fill=color, width=2)
            
            # Draw candle body
            high = max(y1, y2)
            low = min(y1, y2)
            body_height = max(2, abs(y2 - y1))
            draw.rectangle([x1, low, x1 + candle_width, low + body_height], fill=color)
        
        # Draw last candle as a dot
        last_x = x_start + (n - 1) * (candle_width + spacing)
        last_y = y_start + height - int((prices[-1] - min_p) / price_range * height * 0.9) - int(height * 0.05)
        draw.ellipse([last_x, last_y - 3, last_x + candle_width, last_y + 3], fill=green if is_bullish else red)
    
    def get_stats(self) -> Dict[str, Any]:
        """Get engine statistics."""
        return {
            "images_generated": len(self._image_hash_history),
            "unique_prompts": len(self._prompt_history),
            "images_dir": str(self.images_dir),
        }


class ImageComposer:
    """ImageComposer module with reusable templates for Binance Square posts."""
    
    TEMPLATES = {
        "breakout": {"label": "BREAKOUT ALERT"},
        "narrative": {"label": "TRENDING NARRATIVE"},
        "listing": {"label": "BINANCE LISTING"},
        "whale": {"label": "WHALE MOVEMENT"},
        "smart_money": {"label": "SMART MONEY WATCH"},
        "ai_narrative": {"label": "AI NARRATIVE WATCH"},
        "defi": {"label": "DEFI ALERT"},
        "meme": {"label": "MEME WATCH"},
        "default": {"label": "MARKET UPDATE"},
    }
    
    def __init__(self, config=None):
        self.engine = ImageIntelligenceEngine(config)
        self.images_dir = Path("images")
        self.images_dir.mkdir(parents=True, exist_ok=True)
    
    def select_template(self, coin: Dict[str, Any]) -> str:
        """Select best template based on coin catalyst and narrative."""
        catalyst = coin.get("announcement_type", "") or coin.get("catalyst", "")
        narrative = coin.get("narrative", "") or coin.get("skills_narrative", "")
        symbol = coin.get("symbol", "").lower()
        
        if catalyst == "new_listing":
            return "listing"
        if catalyst in ("airdrop", "launchpool"):
            return "listing"
        if catalyst == "delisting":
            return "breakout"
        if "ai" in narrative.lower() or symbol in ("fetch", "agix", "tao", "rndr", "near"):
            return "ai_narrative"
        if "meme" in narrative.lower() or symbol in ("doge", "shib", "pepe", "wif"):
            return "meme"
        if "defi" in narrative.lower() or symbol in ("aave", "uni", "link", "mkr"):
            return "defi"
        if "rwa" in narrative.lower():
            return "narrative"
        # Turnover-to-market-cap percentage is not a breakout or relative-volume signal.
        return "default"
    
    def generate_post_image(
        self,
        coin: Dict[str, Any],
        v5_score: Optional[Dict[str, Any]] = None,
        *,
        draft_content: str,
    ) -> Optional[Path]:
        """Generate an illustrative background with Cloudflare, then render only proven labels."""
        symbol = str(coin.get("symbol") or "").strip().upper()
        asset_id = str(coin.get("asset_id") or "").strip()
        if not re.fullmatch(r"[A-Z0-9]{2,20}", symbol) or not asset_id.startswith("coingecko:"):
            LOGGER.warning("Image generation skipped: canonical asset identity is unavailable")
            return None
        if not isinstance(draft_content, str) or not draft_content.strip():
            LOGGER.warning("Image generation skipped: exact validated draft text is required")
            return None
        try:
            from PIL import ImageOps
            generator = CloudflareWorkersAIImageGenerator()
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            self.images_dir.mkdir(parents=True, exist_ok=True)
            raw_path = self.images_dir / f"{symbol}_{timestamp}_workers_ai_raw.png"
            # No ticker, price, chart, logo or factual assertion enters the generative prompt.
            prompt = (
                "Create a premium abstract editorial illustration for a digital asset research article. "
                "Deep navy and midnight blue palette, subtle luminous interconnected network nodes, "
                "refined geometric depth, restrained cyan accents, clean negative space near the lower third. "
                "Purely illustrative background only. Absolutely no text, letters, numbers, ticker symbols, "
                "logos, flags, charts, candlesticks, prices, arrows, trading signals, watermarks or UI."
            )
            artifact = generator.generate(prompt, raw_path, width=1024, height=1024)
            with Image.open(raw_path) as source:
                if str(source.format or "").upper() != "PNG":
                    raise ValueError("generated background must be PNG")
                canvas = ImageOps.fit(
                    source.convert("RGB"), (1080, 1350),
                    method=Image.Resampling.LANCZOS,
                )
            draw = ImageDraw.Draw(canvas)
            overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            overlay_draw = ImageDraw.Draw(overlay)
            overlay_draw.rectangle((0, 960, 1080, 1350), fill=(5, 12, 24, 190))
            canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
            draw = ImageDraw.Draw(canvas)
            font_path = Path(self.engine.fonts_dir) / "LiberationSans-Bold.ttf"
            if not font_path.is_file():
                raise ValueError("approved deterministic overlay font is unavailable")
            font_sha256 = hashlib.sha256(font_path.read_bytes()).hexdigest()
            title_font = ImageFont.truetype(str(font_path), 42)
            symbol_font = ImageFont.truetype(str(font_path), 82)
            title = "MARKET UPDATE"
            ticker = "$" + symbol
            overlay_items = []
            for text_value, font, y, fill in (
                (title, title_font, 1020, (170, 195, 225)),
                (ticker, symbol_font, 1080, (255, 255, 255)),
            ):
                bounds = draw.textbbox((0, 0), text_value, font=font)
                x = (1080 - (bounds[2] - bounds[0])) // 2
                if x < 0 or y + (bounds[3] - bounds[1]) > 1350:
                    raise ValueError("deterministic overlay would exceed image bounds")
                draw.text((x, y), text_value, font=font, fill=fill)
                actual_bounds = draw.textbbox((x, y), text_value, font=font)
                overlay_items.append({
                    "text": text_value,
                    "bbox": list(actual_bounds),
                    "origin_xy": [x, y],
                    "font_id": "LIBERATION_SANS_BOLD",
                    "font_sha256": font_sha256,
                    "font_size_px": getattr(font, "size", 0),
                    "fill_rgb": list(fill),
                })
            final_path = self.images_dir / f"{symbol}_{timestamp}_workers_ai.png"
            canvas.save(final_path, format="PNG", optimize=True)
            final_bytes = final_path.read_bytes()
            metadata = {
                "provider": "cloudflare_workers_ai",
                "model": artifact.model,
                "request_id": artifact.request_id,
                "generated_at": artifact.generated_at,
                "prompt_hash": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "generation_parameters": {
                    "width": artifact.width, "height": artifact.height,
                    "output_format": artifact.format,
                },
                "source_image_hash": artifact.content_hash,
                "final_image_hash": hashlib.sha256(final_bytes).hexdigest(),
                "draft_hash": hashlib.sha256(draft_content.encode("utf-8")).hexdigest(),
                "asset_id": asset_id,
                "symbol": symbol,
                "dimensions": [1080, 1350],
                "rendered_labels": [title, ticker],
                "visual_overlay": {
                    "background_panel": {
                        "bbox": [0, 960, 1080, 1350],
                        "fill_rgba": [5, 12, 24, 190],
                    },
                    "items": overlay_items,
                },
                "chart_data_refs": [],
                "numeric_overlays": [],
            }
            sidecar = Path(str(final_path) + ".json")
            temporary_sidecar = Path(str(sidecar) + ".tmp")
            temporary_sidecar.write_text(
                json.dumps(metadata, sort_keys=True, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temporary_sidecar, sidecar)
            raw_path.unlink(missing_ok=True)
            LOGGER.info(
                "Cloudflare image generated and composed: model=%s hash=%s bytes=%d",
                artifact.model, metadata["final_image_hash"], len(final_bytes),
            )
            return final_path
        except Exception as exc:
            LOGGER.warning(
                "Cloudflare image generation/compose unavailable for $%s: %s",
                symbol, type(exc).__name__,
            )
            return None


class ImageUploader:
    """Upload authorized media through Binance's native presigned-media flow.

    Legacy GitHub REST/Git repository-write methods are intentionally disabled:
    they are not part of the active publication path and must not mutate the
    application repository or persist credentials.
    """
    
    def __init__(self, config=None):
        self.config = config
        self.images_dir = Path("images")
        self.images_dir.mkdir(parents=True, exist_ok=True)
    
    
    def _verify_url(self, url: str) -> bool:
        """Verify that an image URL is publicly accessible via HEAD request."""
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
                ct = resp.headers.get("Content-Type", "")
                cl = resp.headers.get("Content-Length", "0")
                if status == 200 and "image" in ct:
                    LOGGER.info("URL verified OK: %s (%s, %s bytes)", url, ct, cl)
                    return True
                LOGGER.debug("URL check: HTTP %d, Content-Type: %s", status, ct)
                return status == 200
        except Exception as e:
            LOGGER.debug("URL verification failed for %s: %s", url, e)
            return False
    
    def _url_encode_filename(self, filename: str) -> str:
        """URL-encode special characters in filename for safe URLs."""
        return quote(filename, safe='')
    
    def _build_github_raw_url(self, image_path: Path) -> Optional[str]:
        """Build GitHub raw content URL for image in the repo."""
        gh_repo = os.getenv("GITHUB_REPOSITORY", "")
        if not gh_repo:
            return None
        branch = os.getenv("GITHUB_HEAD_REF") or os.getenv("GITHUB_REF_NAME", "main")
        safe_name = self._url_encode_filename(image_path.name)
        url = f"https://raw.githubusercontent.com/{gh_repo}/{branch}/images/{safe_name}"
        LOGGER.info("Built GitHub raw URL: %s", url)
        return url

    def binance_square_upload(self, image_path: Path) -> Optional[str]:
        """Deprecated GitHub-repository upload path; disabled for safety.

        The active publisher must use ``binance_media_upload`` and the
        authorization-bound Binance presigned-media flow. This legacy method
        previously wrote repository contents through GitHub REST/Git and could
        target an unapproved branch.
        """
        LOGGER.warning(
            "Legacy GitHub repository image upload is disabled; use the authorized Binance media upload flow"
        )
        return None

    def upload(self, image_path: Path) -> tuple:
        """Deprecated generic uploader; fail closed instead of mutating GitHub."""
        LOGGER.warning(
            "Legacy generic image uploader is disabled; use the authorized Binance media upload flow"
        )
        return (None, False)

    def _github_api_upload(self, image_path: Path) -> Optional[str]:
        """Disabled legacy GitHub Contents API write path."""
        LOGGER.warning("Legacy GitHub Contents API image upload is disabled")
        return None

    def _git_push_image(self, image_path: Path) -> Optional[str]:
        """Disabled legacy Git mutation path; never persist credentials or commit files."""
        LOGGER.warning("Legacy Git image upload is disabled")
        return None

    def _gha_env_url(self, image_path: Path) -> Optional[str]:
        """Construct GitHub raw URL from GHA env (file must already be in repo)."""
        gh_repo = os.getenv("GITHUB_REPOSITORY", "")
        if gh_repo:
            branch = os.getenv("GITHUB_HEAD_REF") or os.getenv("GITHUB_REF_NAME", "main")
            safe_name = self._url_encode_filename(image_path.name)
            return f"https://raw.githubusercontent.com/{gh_repo}/{branch}/images/{safe_name}"
        return None

    # ──────────────────────────────────────────────
    # BINANCE SQUARE NATIVE MEDIA UPLOAD
        # ──────────────────────────────────────────────
    # Binance Square Official Image Upload Flow
    # Uses: POST /image/presignedUrl + /image/imageStatus
    # Source: github.com/binance/binance-skills-hub (square-post skill)
    # ──────────────────────────────────────────────
    # ──────────────────────────────────────────────
    
    def request_media_upload_ticket(self, image_path: Path, square_api_key: str) -> Optional[dict]:
        """Request and validate a presign response; caller must persist ticket before PUT."""
        info = self._request_presigned_url(image_path, square_api_key)
        if not isinstance(info, dict):
            return None
        url, ticket = info.get("presignedUrl"), info.get("fileTicket")
        if not isinstance(url, str) or not self._is_allowed_presigned_upload_url(url):
            return None
        if not isinstance(ticket, str) or not ticket.strip() or len(ticket) > 8192:
            return None
        return {"presigned_url": url, "file_ticket": ticket}

    def put_media_upload(self, image_path: Path, presigned_url: str) -> bool:
        if not self._is_allowed_presigned_upload_url(presigned_url):
            return False
        return self._upload_to_presigned_url(image_path, presigned_url) is True

    def poll_media_upload_ticket(self, square_api_key: str, file_ticket: str) -> Optional[str]:
        if not isinstance(file_ticket, str) or not file_ticket.strip() or len(file_ticket) > 8192:
            return None
        return self._poll_image_status(square_api_key, file_ticket)

    def poll_media_upload_ticket_for_recovery(self, square_api_key: str, file_ticket: str) -> MediaTicketPollResult:
        """Poll a persisted ticket with a bounded budget and typed outcome."""

        if not isinstance(file_ticket, str) or not file_ticket.strip() or len(file_ticket) > 8192:
            return MediaTicketPollResult.error("INVALID_TICKET")
        return self._poll_image_status(
            square_api_key, file_ticket, max_retries=3, poll_interval=3, detailed=True,
        )

    def binance_media_upload(self, image_path: Path, square_api_key: str) -> Optional[str]:
        """Upload image via Binance Square official media API.
        
        Flow:
        1. Call /image/presignedUrl → get presigned upload URL + fileTicket
        2. Upload image binary to presigned URL
        3. Poll /image/imageStatus until processed → obtain imageUrl
        4. Return imageUrl for use in content/add as imageList
        
        Returns imageUrl string (https://bin.bnbstatic.com/...) on success, None on failure.
        """
        if not image_path or not image_path.exists():
            LOGGER.warning("binance_media_upload: image missing: %s", image_path)
            return None
        if not square_api_key:
            LOGGER.warning("binance_media_upload: no API key provided")
            return None
        
        file_size = image_path.stat().st_size
        LOGGER.info("Media step 1: image ready — %s (%d bytes)", image_path.name, file_size)
        
        # Step 1: Request presigned upload URL
        upload_info = self._request_presigned_url(image_path, square_api_key)
        if not upload_info:
            LOGGER.warning("Media step 1 FAILED: could not get upload URL")
            return None
        
        presigned_url = upload_info.get("presignedUrl", "")
        file_ticket = upload_info.get("fileTicket", "")
        
        if not presigned_url or not file_ticket:
            LOGGER.warning(
                "Media step 1: upload response missing required presigned URL or file ticket",
            )
            return None
        if not self._is_allowed_presigned_upload_url(presigned_url):
            LOGGER.warning("Media step 1: presigned upload host is not allowlisted")
            return None

        LOGGER.info("Media step 2: validated presigned upload host; file ticket received")
        
        # Step 2: Upload image to presigned URL
        if not self._upload_to_presigned_url(image_path, presigned_url):
            LOGGER.warning("Media step 2 FAILED: image upload to storage failed")
            return None
        
        LOGGER.info("Media step 3: image uploaded to allowlisted storage successfully")
        
        # Step 3: Poll image status until processed
        image_url = self._poll_image_status(square_api_key, file_ticket)
        if image_url:
            LOGGER.info("Media step 4: processed image URL received from Binance")
            return image_url
        
        LOGGER.warning("Media step 4 FAILED: image status polling did not return a valid URL")
        return None
    
    @staticmethod
    def _is_allowed_presigned_upload_url(value: str) -> bool:
        try:
            parsed = urlsplit(value)
            host = (parsed.hostname or "").lower()
            host_labels = host.split(".")
            is_amazon_s3_host = (
                len(host_labels) >= 3
                and host_labels[-2:] == ["amazonaws", "com"]
                and any(
                    label == "s3" or label.startswith("s3-")
                    for label in host_labels[:-2]
                )
            )
            return bool(
                parsed.scheme == "https"
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
                and not parsed.fragment
                and parsed.query
                and (
                    is_amazon_s3_host
                    or host.endswith(".binance.com")
                    or host.endswith(".bnbstatic.com")
                )
            )
        except (TypeError, ValueError):
            return False

    def _request_presigned_url(self, image_path: Path, api_key: str) -> Optional[dict]:
        """Request a presigned upload URL from Binance Square /image/presignedUrl endpoint."""
        payload = {
            "imageName": image_path.name,
        }
        
        headers = {
            "X-Square-OpenAPI-Key": api_key,
            "Content-Type": "application/json",
            "clienttype": "binanceSkill",
        }
        
        url = "https://www.binance.com/bapi/composite/v2/public/pgc/openApi/image/presignedUrl"
        
        try:
            data_bytes = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
            LOGGER.info("Image presignedUrl request: POST /image/presignedUrl imageName=%s", image_path.name)
            with _open_without_redirect(req, timeout=15) as resp:
                resp_body = _read_limited_response(resp, max_bytes=1024 * 1024).decode("utf-8", errors="replace")
            
            LOGGER.info("Image presignedUrl response: HTTP %d", resp.status)
            data = json.loads(resp_body)
            
            if data.get("code") == "000000" and data.get("data"):
                result = data["data"]
                LOGGER.info("Image presignedUrl response contains upload URL and file ticket")
                return result
            else:
                LOGGER.warning("Image presignedUrl FAILED with provider code %s", data.get("code"))
                return None
        except urllib.error.HTTPError as e:
            LOGGER.warning("Image presignedUrl HTTP ERROR %d", e.code)
            return None
        except Exception as e:
            LOGGER.warning("Image presignedUrl FAILED: %s", type(e).__name__)
            return None
    
    def _poll_image_status(self, api_key: str, file_ticket: str, max_retries: int = 10,
                           poll_interval: int = 3, *, detailed: bool = False) -> Optional[str] | MediaTicketPollResult:
        """Poll /image/imageStatus; recovery callers may request typed outcomes.

        The legacy upload path retains its Optional[str] contract. Recovery uses
        detailed=True to distinguish provider failure, processing and poll errors.
        """
        import time as time_module
        poll_error = False
        
        headers = {
            "X-Square-OpenAPI-Key": api_key,
            "Content-Type": "application/json",
            "clienttype": "binanceSkill",
        }
        
        url = "https://www.binance.com/bapi/composite/v2/public/pgc/openApi/image/imageStatus"
        payload = {"fileTicket": file_ticket}
        
        for attempt in range(1, max_retries + 1):
            try:
                data_bytes = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
                with _open_without_redirect(req, timeout=15) as resp:
                    resp_body = _read_limited_response(resp, max_bytes=1024 * 1024).decode("utf-8", errors="replace")
                
                data = json.loads(resp_body)
                
                if data.get("code") == "000000" and data.get("data"):
                    status_data = data["data"]
                    status = status_data.get("status")
                    
                    if status == 1:
                        image_url = status_data.get("imageUrl", "")
                        LOGGER.info("Image status SUCCESS (attempt %d/%d)", attempt, max_retries)
                        if detailed:
                            if isinstance(image_url, str) and image_url.strip():
                                return MediaTicketPollResult.completed(image_url.strip())
                            return MediaTicketPollResult.error("SUCCESS_RESPONSE_MISSING_IMAGE_URL")
                        return image_url
                    elif status == 2:
                        LOGGER.warning("Image status FAILED (attempt %d/%d): provider marked media failed",
                                      attempt, max_retries)
                        if detailed:
                            return MediaTicketPollResult.failed("PROVIDER_REPORTED_FAILURE")
                        return None
                    else:
                        LOGGER.info("Image status processing... (attempt %d/%d, status=%s)",
                                   attempt, max_retries, status)
                else:
                    poll_error = True
                    LOGGER.warning("Image status API error code=%s (attempt %d/%d)",
                                   data.get("code"), attempt, max_retries)
                
            except urllib.error.HTTPError as e:
                poll_error = True
                LOGGER.warning("Image status HTTP ERROR %d (attempt %d/%d)",
                               e.code, attempt, max_retries)
            except Exception as e:
                poll_error = True
                LOGGER.warning("Image status poll error: %s (attempt %d/%d)",
                               type(e).__name__, attempt, max_retries)
            
            if attempt < max_retries:
                LOGGER.info("Waiting %ds before next poll...", poll_interval)
                time_module.sleep(poll_interval)
        
        LOGGER.warning("Image status polling exhausted after %d retries", max_retries)
        if detailed:
            if poll_error:
                return MediaTicketPollResult.error("POLL_REQUEST_FAILED")
            return MediaTicketPollResult.pending("POLL_BUDGET_EXHAUSTED")
        return None
    
    def _upload_to_presigned_url(self, image_path: Path, upload_url: str) -> bool:
        """Upload image binary only to an allowlisted HTTPS storage host."""
        if not self._is_allowed_presigned_upload_url(upload_url):
            LOGGER.warning("Storage upload blocked: presigned upload host is not allowlisted")
            return False
        try:
            with open(image_path, "rb") as f:
                image_data = f.read(10 * 1024 * 1024 + 1)
            if len(image_data) > 10 * 1024 * 1024:
                LOGGER.warning("Storage upload blocked: image exceeds the 10 MiB limit")
                return False
            
            LOGGER.info("Storage upload: sending %d bytes to validated storage host",
                         len(image_data))
            
            # Upload as binary PUT request to the presigned URL
            req = urllib.request.Request(upload_url, data=image_data, method="PUT")
            req.add_header("Content-Type", "image/png")
            
            with _open_without_redirect(req, timeout=30) as resp:
                status = resp.status
                LOGGER.info("Storage upload response: HTTP %d", status)

            # A completed object PUT must be explicitly acknowledged. Do not
            # treat redirects, accepted-but-pending, empty, or error responses
            # as a successful upload; imageStatus polling must only follow a
            # confirmed storage write.
            if status not in (200, 201):
                LOGGER.warning("Storage upload rejected: unexpected HTTP status %d", status)
                return False
            LOGGER.info("Storage upload SUCCESS (HTTP %d)", status)
            return True
            
        except urllib.error.HTTPError as e:
            LOGGER.warning("Storage upload FAILED (HTTP %d)", e.code)
            return False
        except Exception as e:
            LOGGER.warning("Storage upload FAILED: %s", type(e).__name__)
            return False

def _is_postgres_media_connection_failure(exc: BaseException) -> bool:
    """Keep psycopg transport/session failures distinguishable for scheduler recovery."""
    try:
        import psycopg
    except ImportError:
        return False
    return isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError))


def _raise_media_store_failure(exc: Exception, message: str) -> None:
    if _is_postgres_media_connection_failure(exc):
        raise exc
    raise ValueError(message) from None


def upload_authorized_image(
    *,
    authorization,
    dry_run: bool,
    image_path: str | None,
    api_key: str | None,
    symbol: str,
    asset_id: str,
    content: str,
    image_hashes,
    upload_fn,
    visual_validation_check=None,
    media_receipt_store=None,
    media_receipt_loader,
    media_intent_claim=None,
    media_intent_start=None,
    media_ticket_cipher=None,
    media_ticket_store=None,
    media_intent_put_ack=None,
    presign_fn=None,
    put_fn=None,
    poll_fn=None,
    publisher_enabled: bool = False,
) -> str | None:
    """Perform Binance media upload only after exact immutable publication authorization."""
    if dry_run:
        return None
    if not publisher_enabled:
        raise ValueError("PUBLISHER_ENABLED must be true before Binance media upload")
    if not image_path:
        return None
    if authorization is None:
        raise ValueError("publication authorization is required before media upload")
    if not callable(getattr(authorization, "verify_integrity", None)):
        raise ValueError("publication authorization object is invalid")
    if not authorization.verify_integrity():
        raise ValueError("publication authorization integrity check failed")
    reasons = authorization.validate_for_submission(
        symbol=symbol, asset_id=asset_id, content=content,
        image_hashes=image_hashes,
    )
    if reasons:
        raise ValueError("publication authorization rejected media upload: " + ",".join(reasons))
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("Binance Square API key is unavailable")
    if not callable(upload_fn):
        raise ValueError("media upload function is unavailable")
    if not callable(media_receipt_store):
        raise ValueError("persisted media upload receipt store is unavailable")
    if not callable(media_receipt_loader):
        raise ValueError("persisted media upload receipt loader is unavailable")
    if not callable(media_intent_claim) or not callable(media_intent_start):
        raise ValueError("durable media upload intent ownership is unavailable")
    if not isinstance(image_hashes, (list, tuple)) or len(image_hashes) != 1:
        raise ValueError("media upload requires exactly one authorized image hash")
    try:
        with Path(image_path).open("rb") as image_file:
            authorized_image_bytes = image_file.read(10 * 1024 * 1024 + 1)
    except OSError:
        raise ValueError("authorized image file is unavailable") from None
    if len(authorized_image_bytes) > 10 * 1024 * 1024:
        raise ValueError("authorized image file exceeds the 10 MiB limit")
    actual_image_hash = hashlib.sha256(authorized_image_bytes).hexdigest()
    if actual_image_hash != image_hashes[0]:
        raise ValueError("image file bytes do not match the authorized image hash")
    if not callable(visual_validation_check):
        raise ValueError("latest persisted visual validation check is unavailable")
    try:
        current_visual_pass = visual_validation_check(
            authorization.content_hash, actual_image_hash,
        )
    except Exception as exc:
        _raise_media_store_failure(exc, "latest persisted visual validation is unavailable or ambiguous")
    if current_visual_pass is not True:
        raise ValueError("latest persisted visual validation is not current PASS")
    try:
        existing_receipt = media_receipt_loader(
            authorization.authorization_id, actual_image_hash,
        )
    except Exception as exc:
        _raise_media_store_failure(exc, "persisted media upload receipt recovery is unavailable or ambiguous")
    if existing_receipt is not None:
        if not isinstance(existing_receipt, dict):
            raise ValueError("persisted media upload receipt is malformed")
        from layer1.media_upload_receipts import validate_media_upload_receipt
        try:
            verified_receipt = validate_media_upload_receipt(
                authorization_id=authorization.authorization_id,
                quota_reservation_id=authorization.quota_reservation_id,
                draft_hash=authorization.content_hash,
                image_hash=actual_image_hash,
                image_url=existing_receipt.get("image_url"),
                uploaded_at=existing_receipt.get("uploaded_at"),
            )
        except (TypeError, ValueError):
            raise ValueError("persisted media upload receipt does not match exact authorization/image identity") from None
        if existing_receipt != verified_receipt:
            raise ValueError("persisted media upload receipt integrity check failed")
        LOGGER.info("Reusing persisted authorized media receipt; external upload skipped")
        return verified_receipt["image_url"]
    owner_token = uuid.uuid4().hex + uuid.uuid4().hex
    try:
        claim = media_intent_claim(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash,
            image_hash=actual_image_hash,
            owner_token=owner_token,
            lease_seconds=60,
        )
    except Exception as exc:
        _raise_media_store_failure(exc, "durable media upload intent claim is unavailable or ambiguous")
    if not isinstance(claim, dict):
        raise ValueError("durable media upload intent claim returned a malformed result")
    if claim.get("status") != "CLAIMED":
        status = claim.get("status")
        if status == "BUSY":
            raise ValueError("authorized media upload is owned by another active worker")
        if status == "AMBIGUOUS":
            raise ValueError("prior media upload outcome is ambiguous; operator/provider reconciliation is required")
        if status == "COMPLETED":
            raise ValueError("media upload intent is completed but its durable receipt is missing")
        raise ValueError("durable media upload intent state is invalid")
    fencing_token = claim.get("fencing_token")
    if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
        raise ValueError("durable media upload intent fencing token is invalid")
    # Upload a private immutable snapshot, never the mutable source path.
    with tempfile.TemporaryDirectory(prefix="binance-authorized-media-") as snapshot_dir:
        snapshot_path = Path(snapshot_dir) / ("authorized-image" + Path(image_path).suffix)
        snapshot_path.write_bytes(authorized_image_bytes)
        staged = all(callable(value) for value in (media_ticket_store, media_intent_put_ack, presign_fn, put_fn, poll_fn)) and media_ticket_cipher is not None
        if staged:
            presign = presign_fn(snapshot_path, api_key)
            if not isinstance(presign, dict) or not isinstance(presign.get("presigned_url"), str) or not isinstance(presign.get("file_ticket"), str):
                raise ValueError("Binance presign response is invalid")
            identity = {"authorization_id": authorization.authorization_id, "image_hash": actual_image_hash}
            envelope = media_ticket_cipher.encrypt(presign["file_ticket"], identity=identity)
            try:
                saved = media_ticket_store(
                    authorization_id=authorization.authorization_id, image_hash=actual_image_hash,
                    owner_token=owner_token, fencing_token=fencing_token,
                    encrypted_ticket=envelope, key_id=media_ticket_cipher.key_id,
                )
            except Exception as exc:
                _raise_media_store_failure(exc, "encrypted media ticket persistence failed before storage PUT")
            if saved is not True:
                raise ValueError("media upload ownership was lost before ticket persistence")
            try:
                started = media_intent_start(
                    authorization_id=authorization.authorization_id, image_hash=actual_image_hash,
                    owner_token=owner_token, fencing_token=fencing_token,
                )
            except Exception as exc:
                _raise_media_store_failure(exc, "durable media upload start transition is unavailable")
            if started is not True:
                raise ValueError("durable media upload ownership was lost before provider PUT")
            if put_fn(snapshot_path, presign["presigned_url"]) is not True:
                raise ValueError("Binance storage PUT was not acknowledged; upload remains non-retryable")
            if media_intent_put_ack(
                authorization_id=authorization.authorization_id, image_hash=actual_image_hash,
                owner_token=owner_token, fencing_token=fencing_token,
            ) is not True:
                raise ValueError("storage PUT succeeded but durable acknowledgement failed; supervised recovery required")
            image_url = poll_fn(api_key, presign["file_ticket"])
        else:
            # Legacy injected uploader remains for isolated compatibility tests only.
            # The production caller supplies the staged callbacks above.
            try:
                started = media_intent_start(
                    authorization_id=authorization.authorization_id, image_hash=actual_image_hash,
                    owner_token=owner_token, fencing_token=fencing_token,
                )
            except Exception as exc:
                _raise_media_store_failure(exc, "durable media upload start transition is unavailable")
            if started is not True:
                raise ValueError("durable media upload ownership was lost before provider upload")
            image_url = upload_fn(snapshot_path, api_key)
    try:
        parsed = urlsplit(image_url)
        host = (parsed.hostname or "").lower()
        valid_host = host == "bin.bnbstatic.com" or host.endswith(".bnbstatic.com")
        valid_url = (
            parsed.scheme == "https" and valid_host
            and parsed.port in (None, 443)
            and parsed.username is None and parsed.password is None
            and not parsed.fragment
        )
    except (TypeError, ValueError):
        valid_url = False
    if not valid_url:
        raise ValueError("Binance media upload did not return an allowlisted Binance CDN URL")
    media_receipt_store(
        authorization_id=authorization.authorization_id,
        quota_reservation_id=authorization.quota_reservation_id,
        draft_hash=authorization.content_hash,
        image_hash=actual_image_hash,
        image_url=image_url,
        intent_owner_token=owner_token,
        fencing_token=fencing_token,
    )
    return image_url
