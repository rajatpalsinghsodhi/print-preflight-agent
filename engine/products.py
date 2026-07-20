"""
Product catalog with print specifications.
All dimensions in inches. Bleed in inches per side.
"""

PRODUCTS = {
    "business_card": {
        "name": "Business Card",
        "width": 3.5, "height": 2.0,
        "bleed": 0.25,             # 1/4" per side
        "min_dpi": 300,
        "safe_margin": 0.0625,     # 1/16" from cut line
        # Strict requirements
        "cmyk_required": True,
        "strict_dpi": True,        # any DPI below min_dpi is a fail, not a warning
        "check_black_ink": True,   # verify 100K text / rich-black fills
        "max_pages": 2,
    },
    "postcard_4x6": {
        "name": "Postcard 4x6",
        "width": 6.0, "height": 4.0,
        "bleed": 0.25,             # 1/4" per side
        "min_dpi": 300,
        "safe_margin": 0.1875,
    },
    "flyer_letter": {
        "name": "Flyer 8.5x11",
        "width": 8.5, "height": 11.0,
        "bleed": 0.25,             # 1/4" per side
        "min_dpi": 300,
        "safe_margin": 0.0625,     # 1/16" from cut line
        # Strict requirements
        "cmyk_required": True,
        "strict_dpi": True,
        "check_black_ink": True,
        "max_pages": 2,
        "check_orientation": True, # portrait only — landscape submission is a fail
    },
    "flyer_half_letter": {
        "name": "Flyer 8.5x5.5",
        "width": 5.5, "height": 8.5,
        "bleed": 0.25,             # 1/4" per side
        "min_dpi": 300,
        "safe_margin": 0.0625,
        "cmyk_required": True,
        "strict_dpi": True,
        "check_black_ink": True,
        "max_pages": 2,
        "check_orientation": True, # portrait: 5.5" wide x 8.5" tall
    },
    "poster_18x24": {
        "name": "Poster 18x24",
        "width": 18.0, "height": 24.0,
        "bleed": 0.25,
        "min_dpi": 150,
        "safe_margin": 0.5,
    },
    "banner_24x72": {
        "name": "Vinyl Banner 2x6ft",
        "width": 72.0, "height": 24.0,
        "bleed": 0.5,
        "min_dpi": 100,
        "safe_margin": 1.0,
    },
    "sticker_3x3": {
        "name": "Sticker 3x3",
        "width": 3.0, "height": 3.0,
        "bleed": 0.125,
        "min_dpi": 300,
        "safe_margin": 0.125,
    },
}


def get_product(product_id: str) -> dict:
    if product_id not in PRODUCTS:
        raise ValueError(f"Unknown product: {product_id}. Available: {list(PRODUCTS.keys())}")
    return PRODUCTS[product_id]


def build_custom_product(width: float, height: float, bleed: float) -> dict:
    """Build an ephemeral product spec from user-supplied dimensions (in inches)."""
    if width <= 0 or height <= 0:
        raise ValueError("Width and height must be greater than 0 inches.")
    if bleed < 0:
        raise ValueError("Bleed cannot be negative.")
    if bleed > min(width, height) / 2:
        raise ValueError("Bleed is too large for the given dimensions.")
    area = width * height
    # Large-format viewing distance: banners/posters don't need 300 DPI.
    if area > 200:
        min_dpi = 150
    elif area > 50:
        min_dpi = 200
    else:
        min_dpi = 300
    return {
        "name": f'Custom {width:g}"x{height:g}"',
        "width": width, "height": height, "bleed": bleed,
        "min_dpi": min_dpi,
        "safe_margin": bleed,
    }
