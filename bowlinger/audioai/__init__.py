"""Separate audio stage. Video results do not depend on it."""

CLASSES = ("HIT", "EDGE", "PAD", "BOUNCE", "NOT_A_HIT")
REVIEW_LABELS = CLASSES + ("UNSURE",)
FEATURE_NAMES = (
    "peak_loudness",
    "rms",
    "attack",
    "decay",
    "high_freq_energy",
    "spectral_centroid",
    "spectral_bandwidth",
    "mfcc_01",
    "mfcc_02",
    "mfcc_03",
    "mfcc_04",
    "mfcc_05",
    "mfcc_06",
    "mfcc_07",
    "mfcc_08",
    "mfcc_09",
    "mfcc_10",
    "mfcc_11",
    "mfcc_12",
    "mfcc_13",
)
UNCERTAIN_TOP = 0.55
UNCERTAIN_MARGIN = 0.12
MATCH_WINDOW_MS = 50
