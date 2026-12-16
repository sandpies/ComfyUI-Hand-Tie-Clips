/**
 * Editorial Ad Studio — standalone HTC tab for 4-color Swiss graphic & commercial spots.
 *
 * Slot-fill architecture: deterministic 6-section H3 Ref2VA prompt assembly with
 * live visual 4-color swatch cards, 22 verified H3 layout templates, adjustable
 * 3-12 shot decks, Solo/Duo/Trio/Model+Prod/Product-Only ref_plan wiring,
 * multi-hop campaign chaining, and optional one-click local LLM copy cooking
 * via /h3_ref_chain/sandtie/editorial_cook.
 */
import { widgetByName, el, button, widgetOptions } from "./widget_utils.js";
import { buildStyleControls, pushStyle } from "./steer_style.js";
import { files as listMediaFiles, extKind, onFilesChanged, viewUrl, refresh as refreshMediaFiles } from "./media_picker.js";

function parseRefPlanSafe(raw) {
    try {
        const doc = typeof raw === "string" ? JSON.parse(raw || "{}") : (raw || {});
        if (doc && typeof doc === "object") {
            return {
                refs: Array.isArray(doc.refs) ? doc.refs : [],
                subjects: (doc.subjects && typeof doc.subjects === "object") ? doc.subjects : {},
            };
        }
    } catch (_) {}
    return { refs: [], subjects: {} };
}

function refPlanToJsonSafe(plan) {
    const refs = Array.isArray(plan?.refs) ? plan.refs : [];
    const subjects = (plan?.subjects && typeof plan.subjects === "object") ? plan.subjects : {};
    return JSON.stringify({ refs, subjects }, null, 2);
}

const STATE_PROP = "h3_editorial_ad_state";
const MODE_PROP = "h3_editor_mode";
const BACKUP_PROP = "h3_simple_backup_plan";

const EDITORIAL_COOK_URL = "/h3_ref_chain/sandtie/editorial_cook";
const REFBANK_URL = "/h3_ref_chain/sandtie/ref_bank";
const THUMB_URL = "/h3_ref_chain/sandtie/thumb";
const UPLOAD_URL = "/h3_ref_chain/upload";

const PALETTES = [
    { id: "swiss_crimson", name: "Swiss Crimson", bg1: "#F4EFE6", bg2: "#0B0B0C", bg3: "#FFFFFF", accent: "#D91E2A", n1: "warm cream editorial paper", n2: "pure matte black", n3: "crisp white", n4: "saturated crimson red" },
    { id: "chrome_cobalt", name: "Chrome Cobalt", bg1: "#F2F5F9", bg2: "#0A0D14", bg3: "#DCE4F0", accent: "#1D4ED8", n1: "ice white", n2: "obsidian black", n3: "brushed liquid chrome silver", n4: "electric cobalt blue" },
    { id: "gold_noir", name: "Gold Noir", bg1: "#F3EEE3", bg2: "#0A0908", bg3: "#E9DFC8", accent: "#C89B3C", n1: "warm bone ivory", n2: "jet black velvet", n3: "champagne cream", n4: "molten metallic gold" },
    { id: "acid_zine", name: "Acid Zine", bg1: "#EAE7DC", bg2: "#111111", bg3: "#FFFFFF", accent: "#B8F200", n1: "raw matte newsprint", n2: "xerox ink black", n3: "stark white", n4: "radioactive acid lime" },
    { id: "redline_moto", name: "Motorsport", bg1: "#E5E7EB", bg2: "#111317", bg3: "#FFFFFF", accent: "#EF233C", n1: "cool concrete gray", n2: "carbon fiber black", n3: "matte pit-lane white", n4: "racing signal red" },
    { id: "liquid_aqua", name: "Liquid Aqua", bg1: "#ECF6F9", bg2: "#071521", bg3: "#FFFFFF", accent: "#00B4D8", n1: "pearl white", n2: "deep abyssal navy", n3: "frosted glass ice", n4: "electric cyan aqua" },
    { id: "velvet_cinema", name: "Velvet Noir", bg1: "#EFE6DD", bg2: "#140C0C", bg3: "#FAF5F0", accent: "#800F2F", n1: "warm sand paper", n2: "dark espresso black", n3: "ivory white", n4: "deep oxblood velvet" },
    { id: "thermal_pulse", name: "Thermal Pulse", bg1: "#F5F2EB", bg2: "#09090B", bg3: "#FFF4E6", accent: "#FF4D00", n1: "chalk white", n2: "pitch black void", n3: "pale amber glow", n4: "high-voltage infrared orange" },
];

const LAYOUT_GROUPS = [
    {
        group: "1. Graphic & Swiss Type (15)",
        items: [
            { id: "fg_closeup", label: "FG Type Close-Up" },
            { id: "void_backtype", label: "Void Back-Type" },
            { id: "tilted_poster", label: "Tilted Swiss Poster" },
            { id: "vertical_90", label: "90° Vertical Side-Type" },
            { id: "dual_split", label: "Accent Dual-Window Split" },
            { id: "white_slam", label: "Pure-White Power Slam" },
            { id: "intertitle_black", label: "1.2s Black Intertitle" },
            { id: "eyebar_finale", label: "Eye-Bar Finale Slam" },
            { id: "quad_grid", label: "2×2 Quad Grid Panel" },
            { id: "triptych_3", label: "3-Panel Vertical Triptych" },
            { id: "polaroid_drop", label: "Polaroid Frame Drop" },
            { id: "ecom_scroll", label: "E-Commerce Scroll & Toggle" },
            { id: "marquee_ticker", label: "Kinetic Marquee Ticker" },
            { id: "contact_sheet", label: "35mm Contact-Sheet Zoom" },
            { id: "barcode_scan", label: "Barcode Laser Scan Cut" },
        ],
    },
    {
        group: "2. In-Camera & Kinetic Motion (12)",
        items: [
            { id: "vinyl_treadmill", label: "33 RPM Vinyl Treadmill" },
            { id: "print_popup", label: "Print-to-3D Magazine Pop-Up" },
            { id: "infinity_mirror", label: "Infinity Mirror Tunnel" },
            { id: "zero_g_room", label: "Zero-G Levitation Room" },
            { id: "projector_skin", label: "Projector Type on Skin" },
            { id: "silhouette_dbl", label: "In-Body Silhouette Double-Exp" },
            { id: "puddle_pullout", label: "Puddle Reflection Pullout" },
            { id: "glass_undershot", label: "Glass Floor Undershot" },
            { id: "crowd_timelapse", label: "Timelapse Crowd Blur" },
            { id: "bullet_arc_90", label: "90° Bullet-Time Arc (Safe)" },
            { id: "pose_strobe_4", label: "4-Beat Locked Pose Strobe" },
            { id: "iris_pullout", label: "Macro Iris Reflection Pullout" },
        ],
    },
    {
        group: "3. Physical Optics & Luxury Bling (9)",
        items: [
            { id: "uv_blacklight", label: "UV Blacklight Glow-Paint" },
            { id: "laser_cage", label: "Volumetric Laser-Plane Cage" },
            { id: "sheer_curtain", label: "Backlit Sheer Curtain Reveal" },
            { id: "foggy_glass_wipe", label: "Steam-Fogged Glass Hand-Wipe" },
            { id: "prism_bling", label: "Diamond Prism Caustic Bling" },
            { id: "underwater_caustic", label: "Underwater Caustic Light Web" },
            { id: "liquid_ribbon_1000fps", label: "1000fps Liquid-Ribbon Orbit" },
            { id: "kaleidoscope_6", label: "6-Way Crystal Kaleidoscope" },
            { id: "rain_car_window", label: "Rain-Streaked Car Window" },
        ],
    },
    {
        group: "4. Transitions & High-Impact VFX (8)",
        items: [
            { id: "chrome_wipe", label: "Liquid Chrome Curtain Wipe" },
            { id: "flatbed_scan", label: "Flatbed Scanner Light-Bar" },
            { id: "thermal_flir", label: "Thermal Infrared FLIR Pass" },
            { id: "cctv_fisheye", label: "High-Angle Fisheye CCTV" },
            { id: "mirror_shatter", label: "Silent Slow-Mo Mirror Shatter" },
            { id: "led_billboard", label: "Curved City LED Billboard Pullout" },
            { id: "risograph_flash", label: "Risograph Halftone Flash" },
            { id: "neon_finger_ribbon", label: "Air-Drawn Neon Finger Ribbon" },
        ],
    },
    {
        group: "5. Frontier & Surreal Unlocks (6)",
        items: [
            { id: "anamorphic_popout", label: "3D Anamorphic Frame Pop-Out" },
            { id: "cad_blueprint", label: "CAD Blueprint Split-Wipe" },
            { id: "origami_fold", label: "Origami Paper-Fold Reveal" },
            { id: "fingersnap_morph", label: "Zero-Cut Finger-Snap Morph" },
            { id: "mixed_media_2d", label: "Mixed-Media Photoreal + 2D Mascot" },
            { id: "tenet_reverse", label: "Tenet Reverse-Time Split" },
        ],
    },
];

const LANGUAGES = [
    { id: "en", label: "English (EN)" },
    { id: "ko", label: "Korean (한국어)" },
    { id: "ja", label: "Japanese (日本語)" },
    { id: "zh", label: "Chinese (中文)" },
    { id: "es", label: "Spanish (ES)" },
    { id: "fr", label: "French (FR)" },
    { id: "en_ko", label: "Bilingual EN + KR" },
    { id: "en_ja", label: "Bilingual EN + JP" },
];

const SPOT_PRESETS = [
    { id: "kpop_mv", label: "K-Pop Editorial", tone: "kpop_mv", paletteId: "swiss_crimson", beatId: "kpop_808", vocalMode: "rap_lipsync", brief: "high-impact editorial K-pop teaser, sharp attitude" },
    { id: "kpop_karaoke", label: "Karaoke MV Subs", tone: "kpop_karaoke", paletteId: "acid_zine", beatId: "minimal_pluck", vocalMode: "syllable_karaoke", brief: "bold syllable-synced kinetic lyric MV teaser with neon finger trail" },
    { id: "perfume_ad", label: "Perfume Ad", tone: "perfume_ad", paletteId: "gold_noir", beatId: "luxury_strings", vocalMode: "luxury_vo", brief: "nocturnal luxury extrait perfume drop, dark glass and mist" },
    { id: "jewelry_bling", label: "Jewelry / Bling", tone: "jewelry_bling", paletteId: "gold_noir", beatId: "luxury_strings", vocalMode: "luxury_vo", brief: "Cartier-style diamond prism bling and molten gold liquid commercial" },
    { id: "sneaker_drop", label: "Sneaker Drop", tone: "sneaker_drop", paletteId: "acid_zine", beatId: "uk_breakbeat", vocalMode: "rap_lipsync", brief: "limited-run streetwear sneaker launch, raw spec hype" },
    { id: "surveillance_street", label: "CCTV / Thermal", tone: "surveillance_street", paletteId: "thermal_pulse", beatId: "uk_breakbeat", vocalMode: "rap_lipsync", brief: "underground surveillance streetwear drop, thermal FLIR and CCTV" },
    { id: "tech_keynote", label: "Tech Keynote", tone: "tech_keynote", paletteId: "chrome_cobalt", beatId: "minimal_pluck", vocalMode: "luxury_vo", brief: "flagship machined-metal tech reveal, CAD blueprint and zero-lag speed" },
    { id: "beverage_pour", label: "Beverage Pour", tone: "beverage_pour", paletteId: "liquid_aqua", beatId: "funk_bass", vocalMode: "luxury_vo", brief: "ice-cold craft beverage commercial, crisp fizz and pour" },
    { id: "beauty_skin", label: "Beauty Glow", tone: "beauty_skin", paletteId: "velvet_cinema", beatId: "luxury_strings", vocalMode: "luxury_vo", brief: "luminous glass-skin skincare with sheer curtain and condensation reveal" },
    { id: "watch_jewelry", label: "Watch Macro", tone: "watch_jewelry", paletteId: "gold_noir", beatId: "minimal_pluck", vocalMode: "luxury_vo", brief: "obsidian Swiss timepiece and fine jewelry macro showcase" },
    { id: "fashion_morph", label: "Wardrobe Morph", tone: "fashion_morph", paletteId: "swiss_crimson", beatId: "funk_bass", vocalMode: "rap_lipsync", brief: "zero-cut finger-snap wardrobe morph and 4-beat lookbook strobe" },
    { id: "surreal_concept", label: "Surreal Concept", tone: "surreal_concept", paletteId: "chrome_cobalt", beatId: "luxury_strings", vocalMode: "luxury_vo", brief: "Tenet reverse-time rain, UV blacklight glow, and 2D mixed-media reel" },
];

const SUPERCOMBO_PRESETS = [
    { id: "super_apex", label: "★ SUPERCOMBO: APEX 20s", tone: "super_apex", paletteId: "swiss_crimson", beatId: "kpop_808", vocalMode: "rap_lipsync", duration: 20, brief: "20s 10-cut flagship fashion & K-pop overload: barcode scan, iris pullout, marquee, 4-beat strobe, chrome wipe, finger-snap morph, neon ribbon, city billboard" },
    { id: "super_bling", label: "★ SUPERCOMBO: BLING 20s", tone: "super_bling", paletteId: "gold_noir", beatId: "luxury_strings", vocalMode: "luxury_vo", duration: 20, brief: "20s 10-cut Cartier luxury & perfume overload: sheer curtain, foggy glass wipe, diamond prism, 1000fps molten gold, kaleidoscope, silhouette, underwater caustics, 3D pop-out" },
    { id: "super_cyber", label: "★ SUPERCOMBO: CYBER 20s", tone: "super_cyber", paletteId: "acid_zine", beatId: "uk_breakbeat", vocalMode: "rap_lipsync", duration: 20, brief: "20s 10-cut surveillance & tech hype overload: CCTV fisheye, thermal FLIR, CAD blueprint, 35mm contact sheet, risograph flash, flatbed scan, glass undershot, silent shatter" },
    { id: "super_surreal", label: "★ SUPERCOMBO: SURREAL 20s", tone: "super_surreal", paletteId: "chrome_cobalt", beatId: "funk_bass", vocalMode: "rap_lipsync", duration: 20, brief: "20s 10-cut surreal mind-bender: Tenet reverse rain, UV blacklight, laser cage, 2D cartoon mascot, origami fold, vinyl treadmill, zero-G room, midnight rain car window" },
    { id: "super_velocity", label: "★ SUPERCOMBO: VELOCITY 20s", tone: "super_velocity", paletteId: "redline_moto", beatId: "silence_drop", vocalMode: "rap_lipsync", duration: 20, brief: "20s 10-cut motorsport hypercar speed overload: barcode scan, CAD blueprint, marquee, crowd timelapse, 90-deg bullet arc, glass undershot, chrome wipe, city billboard" },
    { id: "super_noir", label: "★ SUPERCOMBO: NOIR 20s", tone: "super_noir", paletteId: "velvet_cinema", beatId: "luxury_strings", vocalMode: "luxury_vo", duration: 20, brief: "20s 10-cut midnight velvet cinema overload: rain car window, sheer curtain, puddle pullout, projector on skin, in-body silhouette, foggy glass wipe, infinity mirror, dual split" },
    { id: "super_stage", label: "★ SUPERCOMBO: STAGE 20s", tone: "super_stage", paletteId: "thermal_pulse", beatId: "kpop_808", vocalMode: "syllable_karaoke", duration: 20, brief: "20s 10-cut idol comeback karaoke MV overload: FG close-up, neon finger ribbon, 4-beat strobe, triptych, 2x2 quad, finger-snap morph, laser cage, pure-white slam" },
    { id: "super_aqua", label: "★ SUPERCOMBO: AQUA 20s", tone: "super_aqua", paletteId: "liquid_aqua", beatId: "funk_bass", vocalMode: "luxury_vo", duration: 20, brief: "20s 10-cut fresh skincare & beverage editorial overload: underwater caustics, foggy glass wipe, e-com scroll, polaroid drop, 3D print pop-up, tilted poster, 1000fps liquid ribbon, prism bling" },
];

const FX_SPICES = [
    { id: "none", label: "Clean Cut" },
    { id: "double_exp", label: "+ Shadow Echo" },
    { id: "whip_pan", label: "+ Whip-Pan Blur" },
    { id: "object_wipe", label: "+ Object-Wipe Swap" },
    { id: "chalk_12fps", label: "+ 12fps Chalk Doodle" },
    { id: "gobo_sweep", label: "+ Gobo Shadow Sweep" },
    { id: "crimson_pop", label: "+ Selective Accent Pop" },
    { id: "zero_g", label: "+ Zero-G Float" },
];

const BEATS = [
    {
        id: "kpop_808",
        label: "128 BPM K-Pop 808 + Live Breaks",
        text: "128 BPM aggressive K-pop hip-hop editorial beat with pounding 808 sub-bass hits, razor-sharp snare claps, live drum breaks, and crisp percussive accents locked tightly to every vocal bar and hard cut",
    },
    {
        id: "funk_bass",
        label: "124 BPM Slapped Funk Bass + Rimshot",
        text: "124 BPM high-fashion slapped funk bassline, crisp woodblock rimshots, tight acoustic kick drum, and clean vinyl snap accents locked to every cut",
    },
    {
        id: "luxury_strings",
        label: "120 BPM Luxury Strings + Cello Sub",
        text: "120 BPM luxury editorial orchestral staccato strings, deep cello sub-drops, and dry cinematic taiko pulse locked to every graphic transition",
    },
    {
        id: "uk_breakbeat",
        label: "132 BPM Raw Breakbeat + Sub",
        text: "132 BPM raw UK garage breakbeat with chopped live snare rolls, heavy sub-bass hits, and crisp hi-hat ticks locked to every hard cut",
    },
    {
        id: "silence_drop",
        label: "126 BPM Dead-Silence → Bass Drop",
        text: "126 BPM dead-silence cold open shattering on cue into a massive 808 bass drop, brass stabs, and stomping stadium drums",
    },
    {
        id: "minimal_pluck",
        label: "122 BPM Minimalist Pluck + Rimshot",
        text: "122 BPM crisp minimalist bass-and-drums editorial groove with tight plucked bass, sharp woodblock rimshots, and punchy four-on-the-floor kick",
    },
];

const PRESET_DECKS = {
    edgy: [
        { layout: "fg_closeup", title: "COLD / BLOOD", bar: "Cold blood, warm lights.", delivery: "cold rhythmic rap", fx: "none", lipsync: true },
        { layout: "void_backtype", title: "KILL THE NOISE", bar: "Kill the noise, own the room.", delivery: "sharp confident rap", fx: "none", lipsync: true },
        { layout: "tilted_poster", title: "REDLINE", bar: "Redline pulse, watch me move.", delivery: "punchy rap", fx: "none", lipsync: false },
        { layout: "vertical_90", title: "GHOST", bar: "Ghost the rules, break the frame.", delivery: "cool rhythmic rap", fx: "double_exp", lipsync: false },
        { layout: "dual_split", title: "BURN / THE CROWN", bar: "Burn the crown, claim the name.", delivery: "staccato fierce rap", fx: "none", lipsync: false },
        { layout: "white_slam", title: "UNTOUCHABLE", bar: "Dead calm, untouchable.", delivery: "explosive rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "CHECKMATE", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "BOW DOWN -> GAME OVER", bar: "Checkmate. Game over.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    luxury: [
        { layout: "fg_closeup", title: "SILK / STEEL", bar: "Silk skin, steel gaze.", delivery: "cool velvet whisper", fx: "none", lipsync: true },
        { layout: "void_backtype", title: "PURE FORM", bar: "Crafted rare, pure form.", delivery: "measured poised voice", fx: "gobo_sweep", lipsync: true },
        { layout: "tilted_poster", title: "ATELIER 09", bar: "Cut sharp, tailored to kill.", delivery: "dry editorial voice", fx: "none", lipsync: false },
        { layout: "vertical_90", title: "ICON", bar: "Every shadow follows me.", delivery: "calm confident voice", fx: "double_exp", lipsync: false },
        { layout: "dual_split", title: "GOLD / CODE", bar: "Gold code, timeless grace.", delivery: "crisp rhythmic voice", fx: "none", lipsync: false },
        { layout: "infinity_mirror", title: "MAISON", bar: "Own the light, hold the room.", delivery: "commanding voice", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "EDITION ONE", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "WEAR POWER -> APEX 09", bar: "Wear power. Own the frame.", delivery: "low decisive voice", fx: "none", lipsync: true },
    ],
    streetwear: [
        { layout: "fg_closeup", title: "DROP / ONE", bar: "Drop one, heavy weight.", delivery: "fierce rhythmic rap", fx: "none", lipsync: true },
        { layout: "glass_undershot", title: "BUILT LOUD", bar: "Built loud, stitched in black.", delivery: "punchy street rap", fx: "whip_pan", lipsync: false },
        { layout: "tilted_poster", title: "SPEC 400G", bar: "Raw cotton, sharp seams.", delivery: "sharp staccato rap", fx: "none", lipsync: false },
        { layout: "vertical_90", title: "STATIC", bar: "Static loud, cut right through.", delivery: "cool rhythmic rap", fx: "chalk_12fps", lipsync: false },
        { layout: "quad_grid", title: "FRONT / LINE", bar: "Front line, first on block.", delivery: "aggressive rap", fx: "none", lipsync: false },
        { layout: "white_slam", title: "LIMITED", bar: "Blink once, already gone.", delivery: "explosive rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "OUT NOW", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "FINAL RUN -> SOLD OUT", bar: "Final run. Sold out.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    fragrance: [
        { layout: "fg_closeup", title: "SKIN / SMOKE", bar: "Dark smoke on bare skin.", delivery: "intimate husky voice", fx: "none", lipsync: true },
        { layout: "projector_skin", title: "AFTER DARK", bar: "One drop owns the midnight.", delivery: "smooth low voice", fx: "gobo_sweep", lipsync: true },
        { layout: "tilted_poster", title: "EXTRAIT", bar: "Cedar, amber, cold glass.", delivery: "crisp rhythmic voice", fx: "none", lipsync: false },
        { layout: "silhouette_dbl", title: "LINGER", bar: "Gone first, felt for hours.", delivery: "hypnotic soft voice", fx: "double_exp", lipsync: false },
        { layout: "dual_split", title: "HEAT / ICE", bar: "Heat on pulse, ice on air.", delivery: "cool staccato voice", fx: "none", lipsync: false },
        { layout: "zero_g_room", title: "OBSESSION", bar: "Close eyes, breathe it in.", delivery: "commanding whisper", fx: "zero_g", lipsync: false },
        { layout: "intertitle_black", title: "NOIR 09", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "UNFORGETTABLE -> LEAVE A MARK", bar: "Leave a mark. Say less.", delivery: "cold intimate voice", fx: "none", lipsync: true },
    ],
    tech: [
        { layout: "fg_closeup", title: "INSTANT / LOCK", bar: "Instant lock, full thrust.", delivery: "sharp rhythmic rap", fx: "none", lipsync: true },
        { layout: "void_backtype", title: "OVERCLOCK", bar: "Push the limit, redline fast.", delivery: "confident tight rap", fx: "whip_pan", lipsync: true },
        { layout: "ecom_scroll", title: "MK-IV", bar: "Machined clean, razor edge.", delivery: "punchy rap", fx: "none", lipsync: false },
        { layout: "crowd_timelapse", title: "VELOCITY", bar: "Full speed while crowds blur.", delivery: "cool rhythmic rap", fx: "double_exp", lipsync: false },
        { layout: "bullet_arc_90", title: "LOCK / LAUNCH", bar: "Lock target, launch clean.", delivery: "staccato fierce rap", fx: "none", lipsync: false },
        { layout: "white_slam", title: "SUPERSONIC", bar: "Break sound, leave the dust.", delivery: "explosive rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "IGNITION", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "NEXT GEN -> FULL THROTTLE", bar: "Ignition. Full throttle.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    kpop_mv: [
        { layout: "fg_closeup", title: "ONE / LOOK", bar: "One look, lock the camera.", delivery: "fierce rhythmic rap", fx: "none", lipsync: true },
        { layout: "marquee_ticker", title: "NEXT ERA", bar: "Next era, take the floor.", delivery: "sharp confident rap", fx: "none", lipsync: true },
        { layout: "pose_strobe_4", title: "LOCKED", bar: "Four beats, every pose hits.", delivery: "punchy rap", fx: "none", lipsync: false },
        { layout: "vertical_90", title: "FLASH", bar: "Strobe hits, we run the stage.", delivery: "cool rhythmic rap", fx: "double_exp", lipsync: false },
        { layout: "dual_split", title: "RED / LIGHT", bar: "Red light, spotlight, go.", delivery: "staccato fierce rap", fx: "none", lipsync: false },
        { layout: "white_slam", title: "DETONATE", bar: "Full volume, we detonate.", delivery: "explosive rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "HARD CUT", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "MAIN STAGE -> ALL EYES", bar: "Hard cut. All eyes here.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    perfume_ad: [
        { layout: "barcode_scan", title: "NOIR 09", bar: "Scanned dark, poured in glass.", delivery: "low velvet voiceover", fx: "none", lipsync: false },
        { layout: "iris_pullout", title: "PURE EXTRAIT", bar: "One drop owns the midnight.", delivery: "intimate husky voice", fx: "none", lipsync: true },
        { layout: "silhouette_dbl", title: "EMBER", bar: "Warm smoke burning under skin.", delivery: "hypnotic soft voice", fx: "none", lipsync: false },
        { layout: "zero_g_room", title: "WEIGHTLESS", bar: "Amber air, suspended in gold.", delivery: "measured luxury voice", fx: "zero_g", lipsync: false },
        { layout: "intertitle_black", title: "AFTER DARK", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "UNFORGETTABLE -> NOIR 09", bar: "After dark. Leave a trail.", delivery: "cold intimate voice", fx: "none", lipsync: true },
    ],
    sneaker_drop: [
        { layout: "contact_sheet", title: "DROP 01", bar: "Off the roll, straight to street.", delivery: "gritty confident rap", fx: "none", lipsync: false },
        { layout: "pose_strobe_4", title: "HEAVY SOLE", bar: "Four angles, built to stomp.", delivery: "punchy street rap", fx: "none", lipsync: false },
        { layout: "risograph_flash", title: "RAW SPEC", bar: "Raw print, stitched in ink.", delivery: "sharp staccato rap", fx: "none", lipsync: false },
        { layout: "glass_undershot", title: "GROUND UP", bar: "Step loud over every frame.", delivery: "aggressive rap", fx: "whip_pan", lipsync: false },
        { layout: "intertitle_black", title: "LIMITED", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "FINAL RUN -> SOLD OUT", bar: "Limited run. Blink and miss.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    tech_keynote: [
        { layout: "barcode_scan", title: "SPEC MK-IV", bar: "Precision milled, zero excess.", delivery: "crisp commercial voiceover", fx: "none", lipsync: false },
        { layout: "marquee_ticker", title: "ZERO LAG", bar: "Faster than light, cool in hand.", delivery: "clean minimalist voiceover", fx: "none", lipsync: false },
        { layout: "ecom_scroll", title: "TITANIUM", bar: "Switch dark, engineered sharp.", delivery: "dry authoritative voiceover", fx: "none", lipsync: false },
        { layout: "zero_g_room", title: "PURE FORM", bar: "Weightless power, built solid.", delivery: "confident keynote voiceover", fx: "zero_g", lipsync: false },
        { layout: "intertitle_black", title: "NEXT GEN", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "REDEFINED -> MK-IV PRO", bar: "Next gen. Ready now.", delivery: "decisive commercial voiceover", fx: "none", lipsync: false },
    ],
    beverage_pour: [
        { layout: "fg_closeup", title: "COLD / CRISP", bar: "Ice cold, crack the seal.", delivery: "bright energetic voiceover", fx: "none", lipsync: false },
        { layout: "marquee_ticker", title: "PURE FIZZ", bar: "Sharp citrus, zero compromise.", delivery: "punchy commercial voiceover", fx: "none", lipsync: false },
        { layout: "glass_undershot", title: "FRESH POUR", bar: "Crystal pour, instant wake.", delivery: "upbeat rhythmic voiceover", fx: "whip_pan", lipsync: false },
        { layout: "white_slam", title: "ZERO SUGAR", bar: "All hit, clean finish.", delivery: "crisp commercial voiceover", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "POUR LOUD", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "CHILL HARD -> DRINK COLD", bar: "Pour loud. Stay sharp.", delivery: "cool decisive voiceover", fx: "none", lipsync: false },
    ],
    beauty_skin: [
        { layout: "iris_pullout", title: "GLASS SKIN", bar: "Pure light, bare radiance.", delivery: "soft editorial voice", fx: "none", lipsync: true },
        { layout: "fg_closeup", title: "SILK / GLOW", bar: "One touch, luminous finish.", delivery: "calm velvet voice", fx: "gobo_sweep", lipsync: true },
        { layout: "tilted_poster", title: "SERUM 09", bar: "Clean formula, effortless sheen.", delivery: "poised luxury voice", fx: "none", lipsync: false },
        { layout: "zero_g_room", title: "WEIGHTLESS", bar: "Feels like air, shines like glass.", delivery: "intimate smooth voice", fx: "zero_g", lipsync: false },
        { layout: "intertitle_black", title: "PURE GLOW", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "BARE LUXURY -> GLOW 09", bar: "Pure glow. Own your light.", delivery: "warm decisive voice", fx: "none", lipsync: true },
    ],
    watch_jewelry: [
        { layout: "barcode_scan", title: "CALIBER 09", bar: "Hand finished, obsidian steel.", delivery: "deep luxury voiceover", fx: "none", lipsync: false },
        { layout: "infinity_mirror", title: "TIMELESS", bar: "Every second cut in gold.", delivery: "measured authoritative voice", fx: "none", lipsync: false },
        { layout: "silhouette_dbl", title: "HERITAGE", bar: "Built to outlast the noise.", delivery: "low resonant voiceover", fx: "none", lipsync: false },
        { layout: "bullet_arc_90", title: "PRECISION", bar: "Locked weight, Swiss craft.", delivery: "dry crisp voiceover", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "EDITION 01", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "OWN TIME -> CALIBER 09", bar: "Own time. Wear legacy.", delivery: "commanding luxury voiceover", fx: "none", lipsync: false },
    ],
    kpop_karaoke: [
        { layout: "neon_finger_ribbon", title: "NEON TRACE", bar: "Draw the light, lock in.", delivery: "slow deliberate rhythmic vocal", fx: "none", lipsync: true },
        { layout: "fg_closeup", title: "ALL EYES", bar: "Watch me shine right now.", delivery: "crisp staccato K-pop vocal", fx: "none", lipsync: true },
        { layout: "led_billboard", title: "CITYWIDE", bar: "Up on the skyline.", delivery: "bold poised vocal", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "MAIN STAGE -> LOCKED IN", bar: "Every voice locked in.", delivery: "cool rhythmic vocal", fx: "none", lipsync: true },
    ],
    jewelry_bling: [
        { layout: "prism_bling", title: "PRISM", bar: "Cut like diamond, pure light.", delivery: "poised luxury voice", fx: "none", lipsync: true },
        { layout: "liquid_ribbon_1000fps", title: "LIQUID GOLD", bar: "Molten gold in slow motion.", delivery: "rich commanding voice", fx: "none", lipsync: false },
        { layout: "kaleidoscope_6", title: "FACET", bar: "Six angles, zero flaw.", delivery: "low velvet voice", fx: "none", lipsync: false },
        { layout: "anamorphic_popout", title: "BREAK FRAME", bar: "Step past the glass.", delivery: "calm luxury voice", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "RADIANCE", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "PURE CARAT -> ICON 09", bar: "Pure radiance. Own the glow.", delivery: "commanding luxury voice", fx: "none", lipsync: true },
    ],
    surveillance_street: [
        { layout: "cctv_fisheye", title: "CAM-04", bar: "Caught on cam, own the hall.", delivery: "sharp gritty rap", fx: "none", lipsync: false },
        { layout: "thermal_flir", title: "HEAT MAP", bar: "High heat, off the charts.", delivery: "punchy street rap", fx: "none", lipsync: false },
        { layout: "flatbed_scan", title: "SCAN 01", bar: "Raw grain, zero filter.", delivery: "cool staccato rap", fx: "none", lipsync: false },
        { layout: "risograph_flash", title: "OFF GRID", bar: "Halftone flash, leave a mark.", delivery: "aggressive rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "ON RADAR", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "NO SIGNAL -> LOCKED ON", bar: "High heat. Caught on cam.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    fashion_morph: [
        { layout: "chrome_wipe", title: "LIQUID", bar: "Wipe the slate, step sharp.", delivery: "cool sleek vocal", fx: "none", lipsync: false },
        { layout: "fingersnap_morph", title: "ONE SNAP", bar: "One snap, whole new look.", delivery: "smooth confident vocal", fx: "none", lipsync: true },
        { layout: "origami_fold", title: "UNFOLD", bar: "Sharp crease, fresh silhouette.", delivery: "punchy editorial vocal", fx: "none", lipsync: false },
        { layout: "pose_strobe_4", title: "FOUR BEATS", bar: "Four poses, zero blink.", delivery: "crisp rhythmic rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "LOOKBOOK", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "NEXT SEASON -> NEW FORM", bar: "One snap. Own the runway.", delivery: "cold decisive vocal", fx: "none", lipsync: true },
    ],
    surreal_concept: [
        { layout: "tenet_reverse", title: "REVERSE", bar: "Time runs back, I walk ahead.", delivery: "calm low cinematic voice", fx: "none", lipsync: true },
        { layout: "uv_blacklight", title: "UV GLOW", bar: "Neon ink in velvet dark.", delivery: "hypnotic cool vocal", fx: "none", lipsync: false },
        { layout: "laser_cage", title: "LASER CUT", bar: "Slice through the haze.", delivery: "poised minimalist voice", fx: "none", lipsync: false },
        { layout: "mixed_media_2d", title: "2D WORLD", bar: "Real frame, cartoon spark.", delivery: "playful crisp voice", fx: "none", lipsync: true },
        { layout: "intertitle_black", title: "DREAM STATE", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "BEYOND REAL -> NO LIMITS", bar: "Beyond real. Zero limits.", delivery: "deep resonant voice", fx: "none", lipsync: true },
    ],
    super_apex: [
        { layout: "barcode_scan", title: "DROP 09", bar: "Scanned clean, drop nine.", delivery: "cold sharp rap", fx: "none", lipsync: false },
        { layout: "iris_pullout", title: "LOCKED IN", bar: "Zoom out fast, locked in.", delivery: "fierce rhythmic rap", fx: "none", lipsync: true },
        { layout: "marquee_ticker", title: "NEXT ERA", bar: "Next era, own the room.", delivery: "confident tight rap", fx: "none", lipsync: false },
        { layout: "pose_strobe_4", title: "FOUR BEATS", bar: "Four poses, zero blink.", delivery: "punchy staccato rap", fx: "none", lipsync: false },
        { layout: "chrome_wipe", title: "LIQUID", bar: "Wipe the chrome, step sharp.", delivery: "cool sleek rap", fx: "none", lipsync: false },
        { layout: "fingersnap_morph", title: "ONE SNAP", bar: "One snap, whole new look.", delivery: "smooth confident rap", fx: "none", lipsync: true },
        { layout: "neon_finger_ribbon", title: "NEON TRACE", bar: "Draw the light across the frame.", delivery: "hypnotic sharp rap", fx: "none", lipsync: true },
        { layout: "led_billboard", title: "CITYWIDE", bar: "Skyline lit, citywide.", delivery: "explosive stadium rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "CHECKMATE", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "BOW DOWN -> APEX 09", bar: "Checkmate. Watch it twice.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    super_bling: [
        { layout: "sheer_curtain", title: "UNVEIL", bar: "Behind the veil, pure gold.", delivery: "soft velvet luxury voice", fx: "none", lipsync: false },
        { layout: "foggy_glass_wipe", title: "CLEAR VIEW", bar: "Wipe the mist, crystal clear.", delivery: "intimate poised voice", fx: "none", lipsync: true },
        { layout: "prism_bling", title: "DIAMOND", bar: "Cut like diamond, catch the light.", delivery: "radiant luxury voice", fx: "none", lipsync: true },
        { layout: "liquid_ribbon_1000fps", title: "MOLTEN", bar: "Molten ribbon, slow the clock.", delivery: "rich commanding voice", fx: "none", lipsync: false },
        { layout: "kaleidoscope_6", title: "SIX FACETS", bar: "Six facets, zero flaw.", delivery: "hypnotic velvet voice", fx: "none", lipsync: false },
        { layout: "silhouette_dbl", title: "EMBER", bar: "Warm smoke burning under skin.", delivery: "low sensual voice", fx: "none", lipsync: false },
        { layout: "underwater_caustic", title: "LIQUID LIGHT", bar: "Liquid gold, drift in air.", delivery: "measured luxury voice", fx: "none", lipsync: false },
        { layout: "anamorphic_popout", title: "BREAK GLASS", bar: "Step straight past the frame.", delivery: "commanding poised voice", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "PURE GOLD", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "UNFORGETTABLE -> MAISON 09", bar: "Pure gold. Leave a mark.", delivery: "cold intimate luxury voice", fx: "none", lipsync: true },
    ],
    super_cyber: [
        { layout: "cctv_fisheye", title: "CAM-04", bar: "Caught on cam, own the hall.", delivery: "gritty sharp rap", fx: "none", lipsync: false },
        { layout: "thermal_flir", title: "HEAT MAP", bar: "High heat, off the scale.", delivery: "aggressive street rap", fx: "none", lipsync: false },
        { layout: "cad_blueprint", title: "BLUEPRINT", bar: "Blueprint sharp, zero waste.", delivery: "crisp staccato rap", fx: "none", lipsync: false },
        { layout: "contact_sheet", title: "35MM RAW", bar: "Pick the roll, jump straight in.", delivery: "punchy rhythmic rap", fx: "none", lipsync: false },
        { layout: "risograph_flash", title: "OFF PRESS", bar: "Halftone flash, raw ink.", delivery: "fierce street rap", fx: "none", lipsync: false },
        { layout: "flatbed_scan", title: "SCAN 01", bar: "Glass scan, every seam.", delivery: "cool detached rap", fx: "none", lipsync: false },
        { layout: "glass_undershot", title: "GROUND UP", bar: "Step loud from the floor up.", delivery: "heavy rhythmic rap", fx: "whip_pan", lipsync: false },
        { layout: "mirror_shatter", title: "SHATTER", bar: "Silent shatter, walk right through.", delivery: "explosive rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "ON RADAR", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "NO SIGNAL -> SOLD OUT", bar: "On radar. Already gone.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    super_surreal: [
        { layout: "tenet_reverse", title: "REVERSE", bar: "Rain climbs up, I walk ahead.", delivery: "calm hypnotic vocal", fx: "none", lipsync: true },
        { layout: "uv_blacklight", title: "UV GLOW", bar: "Neon paint in velvet dark.", delivery: "cool nocturnal vocal", fx: "none", lipsync: false },
        { layout: "laser_cage", title: "LASER CUT", bar: "Laser planes slice the haze.", delivery: "crisp rhythmic vocal", fx: "none", lipsync: false },
        { layout: "mixed_media_2d", title: "2D SPARK", bar: "Cartoon spark in a real room.", delivery: "playful bright vocal", fx: "none", lipsync: true },
        { layout: "origami_fold", title: "UNFOLD", bar: "Fold the page, step out sharp.", delivery: "sharp editorial vocal", fx: "none", lipsync: false },
        { layout: "vinyl_treadmill", title: "33 RPM", bar: "Spin the track, hold the groove.", delivery: "funky rhythmic vocal", fx: "none", lipsync: false },
        { layout: "zero_g_room", title: "WEIGHTLESS", bar: "Zero weight, float in space.", delivery: "smooth poised vocal", fx: "zero_g", lipsync: false },
        { layout: "rain_car_window", title: "AFTER HOURS", bar: "Midnight glass, city glow.", delivery: "low cinematic vocal", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "NO LIMITS", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "BEYOND REAL -> DREAM 09", bar: "No limits. Replay all day.", delivery: "confident decisive vocal", fx: "none", lipsync: true },
    ],
    super_velocity: [
        { layout: "barcode_scan", title: "REDLINE 09", bar: "Redline nine, cold start.", delivery: "sharp aggressive rap", fx: "none", lipsync: false },
        { layout: "cad_blueprint", title: "AERO SPEC", bar: "Aero milled, razor trim.", delivery: "crisp staccato rap", fx: "none", lipsync: false },
        { layout: "marquee_ticker", title: "FULL BOOST", bar: "Full boost, hold the lane.", delivery: "punchy rhythmic rap", fx: "none", lipsync: false },
        { layout: "crowd_timelapse", title: "VELOCITY", bar: "Crowds blur while I lock.", delivery: "cool rapid rap", fx: "none", lipsync: false },
        { layout: "bullet_arc_90", title: "LOCKED IN", bar: "Ninety degrees, dead sharp.", delivery: "fierce confident rap", fx: "none", lipsync: false },
        { layout: "glass_undershot", title: "LAUNCH", bar: "Floor shakes, instant launch.", delivery: "explosive street rap", fx: "whip_pan", lipsync: false },
        { layout: "chrome_wipe", title: "OVERDRIVE", bar: "Chrome flash, overdrive.", delivery: "sleek tight rap", fx: "none", lipsync: false },
        { layout: "led_billboard", title: "TRACK KING", bar: "Skyline owns the pace.", delivery: "commanding stadium rap", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "IGNITION", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "ZERO BRAKES -> REDLINE 09", bar: "Ignition. Zero brakes.", delivery: "cold decisive rap", fx: "none", lipsync: true },
    ],
    super_noir: [
        { layout: "rain_car_window", title: "MIDNIGHT", bar: "Midnight glass, city hum.", delivery: "low velvet luxury voice", fx: "none", lipsync: false },
        { layout: "sheer_curtain", title: "BEHIND VEIL", bar: "Golden drape, step through.", delivery: "intimate soft voice", fx: "none", lipsync: false },
        { layout: "puddle_pullout", title: "MIRROR WET", bar: "Mirror street, rise slow.", delivery: "measured nocturnal voice", fx: "none", lipsync: false },
        { layout: "projector_skin", title: "AFTER DARK", bar: "Light on skin, after dark.", delivery: "husky poised voice", fx: "gobo_sweep", lipsync: true },
        { layout: "silhouette_dbl", title: "DARK SMOKE", bar: "Dark smoke, burning calm.", delivery: "hypnotic low voice", fx: "none", lipsync: false },
        { layout: "foggy_glass_wipe", title: "ONE TOUCH", bar: "Clear the mist, lock eyes.", delivery: "intimate clear voice", fx: "none", lipsync: true },
        { layout: "infinity_mirror", title: "ENDLESS", bar: "Endless halls, zero doubt.", delivery: "commanding velvet voice", fx: "none", lipsync: false },
        { layout: "dual_split", title: "HEAT / ICE", bar: "Heat on pulse, ice on air.", delivery: "cool staccato voice", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "NOCTURNE", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "SAY LESS -> NOIR 09", bar: "Nocturne. Say less.", delivery: "cold intimate voice", fx: "none", lipsync: true },
    ],
    super_stage: [
        { layout: "fg_closeup", title: "ONE / LOOK", bar: "One look, lock on.", delivery: "crisp staccato K-pop vocal", fx: "none", lipsync: true },
        { layout: "neon_finger_ribbon", title: "LIGHT UP", bar: "Draw neon light.", delivery: "bold rhythmic vocal", fx: "none", lipsync: true },
        { layout: "pose_strobe_4", title: "LOCK STEP", bar: "Four steps, dead clean.", delivery: "punchy K-pop rap", fx: "none", lipsync: false },
        { layout: "triptych_3", title: "THREE ANGLES", bar: "Three frames, full glow.", delivery: "sharp rhythmic vocal", fx: "none", lipsync: false },
        { layout: "quad_grid", title: "ALL EYES", bar: "All eyes right here.", delivery: "fierce rhythmic vocal", fx: "none", lipsync: false },
        { layout: "fingersnap_morph", title: "STAGE FLIP", bar: "One snap, stage flip.", delivery: "confident smooth vocal", fx: "none", lipsync: true },
        { layout: "laser_cage", title: "LASER DROP", bar: "Cut through the haze.", delivery: "cool intense vocal", fx: "none", lipsync: false },
        { layout: "white_slam", title: "DETONATE", bar: "Full blast, detonate.", delivery: "explosive stadium vocal", fx: "none", lipsync: false },
        { layout: "intertitle_black", title: "ENCORE", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "MAIN STAGE -> ALL EYES", bar: "Encore. Own the stage.", delivery: "decisive K-pop vocal", fx: "none", lipsync: true },
    ],
    super_aqua: [
        { layout: "underwater_caustic", title: "PURE AQUA", bar: "Pure aqua, crystal glow.", delivery: "bright clean luxury voice", fx: "none", lipsync: false },
        { layout: "foggy_glass_wipe", title: "ICE COLD", bar: "Ice cold, wipe it clean.", delivery: "crisp fresh voice", fx: "none", lipsync: true },
        { layout: "ecom_scroll", title: "REFRESH", bar: "Switch cool, instant wake.", delivery: "upbeat commercial voiceover", fx: "none", lipsync: false },
        { layout: "polaroid_drop", title: "SNAP COOL", bar: "Frozen frame, fresh pour.", delivery: "playful crisp voice", fx: "none", lipsync: false },
        { layout: "print_popup", title: "3D SPLASH", bar: "Off the page, crisp splash.", delivery: "energetic editorial voice", fx: "none", lipsync: false },
        { layout: "tilted_poster", title: "CRISP 09", bar: "Clean cut, summer edge.", delivery: "cool poised voice", fx: "none", lipsync: false },
        { layout: "liquid_ribbon_1000fps", title: "ZERO DRAG", bar: "Liquid wave, zero drag.", delivery: "smooth luxury voice", fx: "none", lipsync: false },
        { layout: "prism_bling", title: "GLASS GLOW", bar: "Glass glow, pure shine.", delivery: "radiant clear voice", fx: "none", lipsync: true },
        { layout: "intertitle_black", title: "PURE DROP", bar: "", delivery: "", fx: "none", lipsync: false },
        { layout: "eyebar_finale", title: "STAY CRISP -> AQUA 09", bar: "Pure drop. Stay sharp.", delivery: "bright decisive voice", fx: "none", lipsync: true },
    ],
};

const EXTRA_SHOT_POOL = [
    { layout: "marquee_ticker", title: "NEXT ERA", bar: "Scroll past the static, stay locked.", delivery: "cool rhythmic rap", fx: "none", lipsync: false },
    { layout: "pose_strobe_4", title: "LOCKED", bar: "Four sharp poses, zero blink.", delivery: "punchy rap", fx: "none", lipsync: false },
    { layout: "contact_sheet", title: "OFF PRESS", bar: "Pick the hero frame, roll live.", delivery: "gritty confident rap", fx: "none", lipsync: false },
    { layout: "risograph_flash", title: "RAW PRINT", bar: "Halftone flash, leave a mark.", delivery: "sharp staccato rap", fx: "none", lipsync: false },
    { layout: "barcode_scan", title: "DROP 09", bar: "Scan the tag, unlock the drop.", delivery: "cool confident vocal", fx: "none", lipsync: false },
    { layout: "iris_pullout", title: "VERIFIED", bar: "Zoom out clean, own the set.", delivery: "low poised vocal", fx: "none", lipsync: false },
    { layout: "vinyl_treadmill", title: "33 RPM", bar: "Spin the room, hold the groove.", delivery: "cool rhythmic rap", fx: "none", lipsync: false },
    { layout: "print_popup", title: "OFF THE PAGE", bar: "Step off the page, live in 3D.", delivery: "sharp confident rap", fx: "none", lipsync: false },
    { layout: "triptych_3", title: "THREE / ANGLES", bar: "Every angle hits the mark.", delivery: "staccato rap", fx: "none", lipsync: false },
    { layout: "puddle_pullout", title: "MIRROR LINE", bar: "Flip the ground, own the sky.", delivery: "punchy rap", fx: "none", lipsync: false },
];

const CAST_MODES = [
    { id: "solo", label: "Solo" },
    { id: "duo", label: "Duo" },
    { id: "trio", label: "Trio" },
    { id: "product", label: "Model+Prod" },
    { id: "product_only", label: "Product Only" },
];

const PERF_LABELS = {
    motion: ["Freeze (-2)", "Slow (-1)", "Nat (0)", "Brisk (+1)", "Max (+2)"],
    energy: ["Hush (-2)", "Calm (-1)", "Steady (0)", "Charged (+1)", "Peak (+2)"],
    life: ["Lock (-2)", "Subtle (-1)", "Nat (0)", "Alive (+1)", "Hyper (+2)"],
};

function clone(x) {
    return JSON.parse(JSON.stringify(x));
}

function commitWidget(node, w, value) {
    if (!w) return;
    w.value = value;
    try { w.callback?.(value, node.graph?.canvas, node); } catch (_) {}
    node.graph?.setDirtyCanvas?.(true, true);
}

function matchWidgetOption(w, candidates) {
    const raw = widgetOptions(w)?.values;
    const opts = typeof raw === "function" ? raw() : raw;
    if (!Array.isArray(opts) || !opts.length) return null;
    for (const c of candidates) {
        const hit = opts.find((o) => String(o).toLowerCase() === String(c).toLowerCase());
        if (hit !== undefined) return hit;
    }
    for (const c of candidates) {
        const hit = opts.find((o) => String(o).toLowerCase().includes(String(c).toLowerCase()));
        if (hit !== undefined) return hit;
    }
    return null;
}

function hexToNaturalName(hex) {
    if (!hex || hex.length < 7) return "neutral tone";
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    const max = Math.max(r, g, b);
    const min = Math.min(r, g, b);
    const l = (max + min) / 510;
    const d = max - min;
    const s = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1)) / 255;
    if (l < 0.12) return "pure matte black";
    if (l > 0.93 && s < 0.15) return "crisp white";
    if (s < 0.14) return l > 0.72 ? "warm light gray" : (l > 0.35 ? "concrete slate gray" : "deep charcoal");
    let h = 0;
    if (d !== 0) {
        if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) * 60;
        else if (max === g) h = ((b - r) / d + 2) * 60;
        else h = ((r - g) / d + 4) * 60;
    }
    const tone = l > 0.72 ? "pale " : (l < 0.32 ? "deep " : "vivid ");
    if (h < 18 || h >= 342) return `${tone}crimson red`;
    if (h < 42) return `${tone}tangerine orange`;
    if (h < 68) return l > 0.8 ? "warm cream ivory" : `${tone}gold yellow`;
    if (h < 150) return h < 95 ? "electric acid lime" : `${tone}emerald green`;
    if (h < 200) return `${tone}cyan aqua`;
    if (h < 255) return `${tone}cobalt blue`;
    if (h < 295) return `${tone}violet purple`;
    return `${tone}magenta rose`;
}

function lum(hex) {
    if (!hex || hex.length < 7) return 0.5;
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255;
}

function computeTimestamps(shots, totalSec) {
    const weights = shots.map((s, i) => {
        if (s.layout === "intertitle_black") return 0.65;
        if (i === shots.length - 1) return 1.45;
        if (i === 0) return 1.15;
        return 1.0;
    });
    const sumW = weights.reduce((a, b) => a + b, 0) || 1;
    let cursor = 0;
    return shots.map((_, i) => {
        const start = cursor;
        const dur = (weights[i] / sumW) * totalSec;
        cursor += dur;
        const end = i === shots.length - 1 ? totalSec + 0.042 : cursor;
        const fmt = (sec, isEnd) => {
            const m = Math.floor(sec / 60);
            const s = sec % 60;
            return `${String(m).padStart(2, "0")}:${s.toFixed(isEnd ? 3 : 1).padStart(isEnd ? 6 : 4, "0")}`;
        };
        return [fmt(start, false), fmt(end, i === shots.length - 1)];
    });
}

function defaultState() {
    const p = PALETTES[0];
    return {
        castMode: "solo",
        paletteId: p.id,
        customColors: { bg1: p.bg1, bg2: p.bg2, bg3: p.bg3, accent: p.accent, n1: p.n1, n2: p.n2, n3: p.n3, n4: p.n4 },
        aspect: "3:4",
        duration: 15,
        hops: 1,
        activeHop: 1,
        brand: "APEX 09",
        cta: "DROP 01",
        stampBrand: true,
        brief: "",
        vocalMode: "rap_lipsync",
        beatId: "kpop_808",
        tone: "edgy",
        language: "en",
        guards: { unisex: true, noSynth: true, pureBgm: true, lipSync: true, intertitle: true, masterDrivesMv: true },
        dials: { motion: 3, energy: 3, life: 3, expr: "Fierce", scope: "blocks_0_24 (voice safe)", sound: "pure_bgm" },
        hopShots: {
            1: clone(PRESET_DECKS.edgy),
            2: clone(PRESET_DECKS.streetwear),
            3: clone(PRESET_DECKS.luxury),
        },
    };
}

export function createEditorialAdTab(node, {
    onWritten,
    onRefsChanged,
    onOpenMedia,
    standalone = false,
    readRefPlanJson,
    writeRefPlanJson,
    onAcceptPrompt,
} = {}) {
    const root = el("div", "h3ed-root");

    let state = defaultState();
    let refBankCache = [];
    let busy = false;
    let biblePopoverSlot = null;

    function loadState() {
        const saved = node.properties?.[STATE_PROP];
        if (saved && typeof saved === "object") {
            const def = defaultState();
            state = Object.assign({}, def, saved);
            state.customColors = Object.assign({}, def.customColors, saved.customColors || {});
            state.guards = Object.assign({}, def.guards, saved.guards || {});
            state.dials = Object.assign({}, def.dials, saved.dials || {});
            state.hopShots = Object.assign({}, def.hopShots, saved.hopShots || {});
            for (const hk of [1, 2, 3]) {
                if (!Array.isArray(state.hopShots[hk]) || state.hopShots[hk].length < 3) {
                    state.hopShots[hk] = clone(PRESET_DECKS.edgy);
                }
            }
        }
    }

    function saveState() {
        node.properties ??= {};
        node.properties[STATE_PROP] = clone(state);
    }

    function activeShots() {
        const hk = state.activeHop || 1;
        if (!Array.isArray(state.hopShots[hk]) || state.hopShots[hk].length < 3) {
            state.hopShots[hk] = clone(PRESET_DECKS.edgy);
        }
        return state.hopShots[hk];
    }

    function activeColors() {
        const c = state.customColors;
        const found = PALETTES.find((p) => p.id === state.paletteId);
        return {
            ...c,
            name: state.paletteId === "custom" ? "Custom Swatch" : (found?.name || "Custom Swatch"),
            textOn1: lum(c.bg1) > 0.55 ? "#0B0B0C" : "#FFFFFF",
            textOn2: lum(c.bg2) > 0.55 ? "#0B0B0C" : "#FFFFFF",
            textOn3: lum(c.bg3) > 0.55 ? "#0B0B0C" : "#FFFFFF",
            textOnAcc: lum(c.accent) > 0.6 ? "#0B0B0C" : "#FFFFFF",
            promptDesc: `${c.n1}, ${c.n2}, ${c.n3}, and ${c.n4}`,
        };
    }

    /* -- Ref Plan (real ComfyUI node ref_plan sync) ----------------------- */
    function readRefRows() {
        const raw = readRefPlanJson ? String(readRefPlanJson() || "") : String(widgetByName(node, "ref_plan")?.value || "");
        return parseRefPlanSafe(raw);
    }

    function writeRefSlot(slotIdx, item) {
        const plan = readRefRows();
        const refs = (plan.refs || []).slice();
        while (refs.length <= slotIdx) {
            const n = refs.length + 1;
            refs.push({ tag: `ref_${n}`, file: "" });
        }
        const isProdSlot =
            state.castMode === "product_only" ||
            (state.castMode === "product" && slotIdx >= 1);
        if (!item) {
            refs.splice(slotIdx, 1);
        } else {
            const baseTag = item.tag || (isProdSlot ? `prod_${slotIdx + 1}` : `s${slotIdx + 1}`);
            const row = {
                tag: String(baseTag).replace(/^@/, ""),
                file: item.file || "",
                retention: "fully_preserved",
            };
            if (!isProdSlot) row.subject = slotIdx + 1;
            if (item.desc) row.desc = item.desc;
            if (item.voice) row.voice = item.voice;
            refs[slotIdx] = row;
        }
        const cleanRefs = refs.filter((r) => r && (r.file || r.legacy_slot));
        const nextJson = refPlanToJsonSafe({ refs: cleanRefs, subjects: plan.subjects || {} });
        if (writeRefPlanJson) writeRefPlanJson(nextJson);
        else commitWidget(node, widgetByName(node, "ref_plan"), nextJson);
        onRefsChanged?.();
        renderRefSlots();
        renderPrompt();
    }

    function thumbSrcFor(file) {
        if (!file) return "";
        return `${THUMB_URL}?file=${encodeURIComponent(file)}`;
    }

    /* -- Status Toast ----------------------------------------------------- */
    const statusLine = el("div", "h3ed-status", "Ready — pick a 4-color system, adjust cuts, or click Auto-Cook (LLM).");
    function say(msg, kind = "hint") {
        statusLine.textContent = msg;
        statusLine.dataset.kind = kind;
    }

    /* -- Top Strip -------------------------------------------------------- */
    const topBar = el("div", "h3ed-topbar");
    const topLeft = el("div", "h3ed-row");
    topLeft.append(
        el("span", "h3ed-title", "✦ EDITORIAL AD STUDIO"),
        el("span", "h3ed-badge", ""),
    );
    const badgeEl = topLeft.lastChild;
    const topRight = el("div", "h3ed-row");
    const resetBtn = button("Reset Deck", "Reset Editorial Ad Studio defaults", () => {
        state = defaultState();
        saveState();
        renderAll();
        say("Editorial Ad Studio reset to Swiss Crimson defaults.");
    }, "h3e-btn");
    topRight.append(resetBtn);
    topBar.append(topLeft, topRight);

    /* -- ROW 1: Cast/Assets + Spot Brief / LLM ---------------------------- */
    const row1 = el("div", "h3ed-grid-top");

    // Card 1: Cast & Assets
    const castCard = el("div", "h3ed-card");
    const castHead = el("div", "h3ed-card-head");
    castHead.append(el("span", "h3ed-sec-title", "1. CAST & ASSETS (LIVE REF_PLAN)"));
    const castModeBar = el("div", "h3ed-seg");
    const castModeBtns = new Map();
    for (const cm of CAST_MODES) {
        const b = button(cm.label, `Switch cast layout to ${cm.label}`, () => {
            state.castMode = cm.id;
            if (cm.id === "product_only") {
                for (const hk of [1, 2, 3]) {
                    (state.hopShots[hk] || []).forEach((s) => { s.lipsync = false; });
                }
            }
            saveState();
            renderCastMode();
            renderRefSlots();
            renderStoryboard();
            renderPrompt();
        }, "h3ed-seg-btn");
        castModeBtns.set(cm.id, b);
        castModeBar.appendChild(b);
    }
    castHead.appendChild(castModeBar);
    castCard.appendChild(castHead);

    const refSlotsWrap = el("div", "h3ed-slots");
    castCard.appendChild(refSlotsWrap);

    // Bible Popover Container (inline drawer inside Cast Card)
    const bibleDrawer = el("div", "h3ed-bible-drawer");
    bibleDrawer.hidden = true;
    const bibleHead = el("div", "h3ed-row-between");
    const bibleTitle = el("span", "h3ed-mini-lbl", "Pick from Reference Bible");
    const bibleSearch = el("input", "h3ed-input h3ed-bible-search");
    bibleSearch.placeholder = "Search Bible name, @tag, desc…";
    const bibleClose = button("×", "Close Bible picker", () => { bibleDrawer.hidden = true; biblePopoverSlot = null; }, "h3e-btn");
    bibleHead.append(bibleTitle, bibleSearch, bibleClose);
    const bibleGrid = el("div", "h3ed-bible-grid");
    bibleDrawer.append(bibleHead, bibleGrid);
    castCard.appendChild(bibleDrawer);

    const hiddenUpload = document.createElement("input");
    hiddenUpload.type = "file";
    hiddenUpload.accept = "image/*";
    hiddenUpload.hidden = true;
    castCard.appendChild(hiddenUpload);

    let uploadTargetSlot = 0;
    hiddenUpload.addEventListener("change", async () => {
        const file = hiddenUpload.files?.[0];
        hiddenUpload.value = "";
        if (!file) return;
        say(`Uploading ${file.name} to h3_refs…`, "hint");
        try {
            const fd = new FormData();
            fd.append("files", file, file.name);
            const r = await fetch(UPLOAD_URL, { method: "POST", body: fd });
            const j = await r.json().catch(() => ({}));
            const savedName = j?.files?.[0]?.name;
            if (!r.ok || !j?.ok || !savedName) throw new Error(j?.error || `Upload failed (${r.status})`);
            refreshMediaFiles?.();
            writeRefSlot(uploadTargetSlot, {
                tag: `ref_${uploadTargetSlot + 1}`,
                file: savedName,
            });
            if (uploadTargetSlot === 1 && state.castMode === "solo") state.castMode = "duo";
            if (uploadTargetSlot === 2 && (state.castMode === "solo" || state.castMode === "duo")) state.castMode = "trio";
            saveState();
            renderCastMode();
            renderStoryboard();
            renderPrompt();
            say(`Uploaded & bound ${savedName} to <Pic ${uploadTargetSlot + 1}>.`, "ok");
        } catch (err) {
            say(`Upload error: ${err.message}`, "error");
        }
    });

    async function openBibleForSlot(slotIdx) {
        biblePopoverSlot = slotIdx;
        bibleTitle.textContent = `Assign Reference Bible → <Pic ${slotIdx + 1}>`;
        bibleDrawer.hidden = false;
        bibleGrid.innerHTML = `<div class="h3ed-muted">Loading Reference Bible…</div>`;
        try {
            const r = await fetch(REFBANK_URL);
            const j = await r.json().catch(() => ({}));
            refBankCache = Array.isArray(j?.items) ? j.items : (Array.isArray(j?.entries) ? j.entries : []);
            renderBibleItems();
        } catch (err) {
            bibleGrid.innerHTML = `<div class="h3ed-muted">Could not load Reference Bible: ${err.message}</div>`;
        }
    }

    function renderBibleItems() {
        const q = bibleSearch.value.trim().toLowerCase();
        const items = refBankCache.filter((it) => {
            if (!it?.file) return false;
            if (!q) return true;
            const hay = `${it.name || ""} ${it.tag || ""} ${it.desc || ""} ${it.role || ""}`.toLowerCase();
            return hay.includes(q);
        });
        bibleGrid.innerHTML = "";
        if (!items.length) {
            bibleGrid.appendChild(el("div", "h3ed-muted", "No matching Reference Bible entries. Upload an image directly instead."));
            return;
        }
        items.slice(0, 32).forEach((it) => {
            const card = el("button", "h3ed-bible-item");
            card.type = "button";
            const img = document.createElement("img");
            img.src = thumbSrcFor(it.file);
            img.alt = it.name || it.file;
            img.onerror = () => { img.src = viewUrl(it.file); };
            const lbl = el("span", "h3ed-bible-name", it.name || it.tag || it.file);
            card.append(img, lbl);
            card.onclick = () => {
                if (biblePopoverSlot == null) return;
                writeRefSlot(biblePopoverSlot, {
                    tag: it.tag || `ref_${biblePopoverSlot + 1}`,
                    file: it.file,
                    desc: it.desc || "",
                    voice: it.voice || "",
                });
                if (biblePopoverSlot === 1 && state.castMode === "solo") state.castMode = "duo";
                if (biblePopoverSlot === 2 && (state.castMode === "solo" || state.castMode === "duo")) state.castMode = "trio";
                bibleDrawer.hidden = true;
                biblePopoverSlot = null;
                saveState();
                renderCastMode();
                renderStoryboard();
                renderPrompt();
                say(`Assigned ${it.name || it.file} to ref_plan.`, "ok");
            };
            bibleGrid.appendChild(card);
        });
    }
    bibleSearch.addEventListener("input", renderBibleItems);

    // Card 2: Spot Brief & Ape-Proof LLM Engine
    const briefCard = el("div", "h3ed-card");
    const briefHead = el("div", "h3ed-card-head");
    briefHead.append(el("span", "h3ed-sec-title", "2. SPOT BRIEF & APE-PROOF LLM ENGINE"));
    const fmtRow = el("div", "h3ed-row");

    const aspectSel = el("select", "h3ed-select");
    [["3:4", "3:4 Editorial"], ["9:16", "9:16 Reels"], ["16:9", "16:9 Cinema"]].forEach(([v, l]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        aspectSel.appendChild(o);
    });
    const durSel = el("select", "h3ed-select");
    [["15", "15s Spot"], ["20", "20s Spot"]].forEach(([v, l]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        durSel.appendChild(o);
    });
    const hopSel = el("select", "h3ed-select");
    [["1", "1 Hop"], ["2", "2 Hops (30s)"], ["3", "3 Hops (45s)"]].forEach(([v, l]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        hopSel.appendChild(o);
    });
    fmtRow.append(aspectSel, durSel, hopSel);
    briefHead.appendChild(fmtRow);
    briefCard.appendChild(briefHead);

    const briefRow = el("div", "h3ed-brief-row");
    const briefInput = el("input", "h3ed-input h3ed-flex1");
    briefInput.placeholder = "Optional 2-5 words (or leave blank — LLM auto-cooks 1:1 rhyming bars + display type)…";
    const cookBtn = button("⚡ Auto-Cook (LLM)", "Ask active HTC local LLM to write 1:1 synced display titles & rhyming bars for every cut", () => runEditorialCook(false), "h3e-btn h3ed-btn-primary");
    const cookAllBtn = button("⚡ Cook All Hops", "Cook distinct Act 1 / Act 2 / Act 3 copy across all campaign hops", () => runEditorialCook(true), "h3e-btn");
    const remixBtn = button("♻ Instant Deck", "0-VRAM instant copy swap from built-in decks", () => {
        const keys = Object.keys(PRESET_DECKS);
        const curIdx = keys.indexOf(state.tone);
        const next = keys[(curIdx + 1) % keys.length];
        state.tone = next;
        toneSel.value = next;
        applyDeckCopyOnly(PRESET_DECKS[next]);
        saveState();
        renderStoryboard();
        renderPrompt();
        say(`Swapped bars to 0-VRAM "${next}" deck (layouts preserved).`, "ok");
    }, "h3e-btn");
    const surpriseBtn = button("🎲", "Randomize palette + tone + layouts", () => {
        const p = PALETTES[Math.floor(Math.random() * PALETTES.length)];
        state.paletteId = p.id;
        state.customColors = { bg1: p.bg1, bg2: p.bg2, bg3: p.bg3, accent: p.accent, n1: p.n1, n2: p.n2, n3: p.n3, n4: p.n4 };
        const keys = Object.keys(PRESET_DECKS);
        const next = keys[Math.floor(Math.random() * keys.length)];
        state.tone = next;
        const targetLen = activeShots().length;
        state.hopShots[state.activeHop] = clone(PRESET_DECKS[next]);
        setShotCount(targetLen, false);
        saveState();
        renderAll();
        say(`Surprise roll: ${p.name} + ${next} deck.`, "ok");
    }, "h3e-btn");
    briefRow.append(briefInput, cookBtn, cookAllBtn, remixBtn, surpriseBtn);
    briefCard.appendChild(briefRow);

    // Quick-click Commercial & Advertorial Spot Presets (ape-proof)
    const presetRow = el("div", "h3ed-preset-chips");
    presetRow.append(el("span", "h3ed-mini-lbl", "Spot Presets:"));
    SPOT_PRESETS.forEach((sp) => {
        const chip = el("button", "h3ed-chip");
        chip.type = "button";
        chip.textContent = sp.label;
        chip.title = `Load ${sp.label} palette, beat, brief & verified shot deck`;
        chip.onclick = () => {
            state.brief = sp.brief;
            state.tone = sp.tone;
            state.beatId = sp.beatId;
            if (sp.vocalMode) state.vocalMode = sp.vocalMode;
            const p = PALETTES.find((x) => x.id === sp.paletteId);
            if (p) {
                state.paletteId = p.id;
                state.customColors = { bg1: p.bg1, bg2: p.bg2, bg3: p.bg3, accent: p.accent, n1: p.n1, n2: p.n2, n3: p.n3, n4: p.n4 };
            }
            const deck = clone(PRESET_DECKS[sp.tone] || PRESET_DECKS.edgy);
            if (state.castMode === "product_only") deck.forEach((s) => { s.lipsync = false; });
            state.hopShots[state.activeHop] = deck;
            saveState();
            renderAll();
            say(`Loaded "${sp.label}" commercial preset (${deck.length} cuts). Hit ⚡ Auto-Cook (LLM) to customize copy.`, "ok");
        };
        presetRow.appendChild(chip);
    });
    briefCard.appendChild(presetRow);

    // 20s 10-Cut Supercombo Showcase Demos
    const superRow = el("div", "h3ed-preset-chips");
    superRow.append(el("span", "h3ed-mini-lbl h3ed-accent-txt", "20s Supercombos:"));
    SUPERCOMBO_PRESETS.forEach((sp) => {
        const chip = el("button", "h3ed-chip h3ed-chip-super");
        chip.type = "button";
        chip.textContent = sp.label;
        chip.title = `Load 20s 10-cut ${sp.label} showcase (instant ready-to-render banger)`;
        chip.onclick = () => {
            state.brief = sp.brief;
            state.tone = sp.tone;
            state.beatId = sp.beatId;
            state.vocalMode = sp.vocalMode;
            state.duration = sp.duration || 20;
            const p = PALETTES.find((x) => x.id === sp.paletteId);
            if (p) {
                state.paletteId = p.id;
                state.customColors = { bg1: p.bg1, bg2: p.bg2, bg3: p.bg3, accent: p.accent, n1: p.n1, n2: p.n2, n3: p.n3, n4: p.n4 };
            }
            const deck = clone(PRESET_DECKS[sp.tone] || PRESET_DECKS.super_apex);
            if (state.castMode === "product_only") deck.forEach((s) => { s.lipsync = false; });
            state.hopShots[state.activeHop] = deck;
            saveState();
            renderAll();
            say(`Loaded ${sp.label} (20s · ${deck.length} cuts). Ready to Accept → Simple immediately or tweak with ⚡ Auto-Cook.`, "ok");
        };
        superRow.appendChild(chip);
    });
    briefCard.appendChild(superRow);

    // 4-column selectors: Vocal Sync, Beat, Copy Tone, Language
    const selGrid = el("div", "h3ed-sel-grid h3ed-sel-grid-4");
    const vocalSel = el("select", "h3ed-select");
    [
        ["rap_lipsync", "1:1 Rap VO + Close-Up Lip-Sync"],
        ["syllable_karaoke", "Syllable-Sync Kinetic Subs (Native)"],
        ["luxury_vo", "Luxury Spoken Manifesto (Dry VO)"],
        ["duo_trade", "Duo/Trio Call-and-Response"],
        ["silent_type", "Beat-Only Kinetic Type (No Vocals)"],
    ].forEach(([v, l]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        vocalSel.appendChild(o);
    });
    const beatSel = el("select", "h3ed-select");
    BEATS.forEach((b) => {
        const o = document.createElement("option");
        o.value = b.id; o.textContent = b.label;
        beatSel.appendChild(o);
    });
    const toneSel = el("select", "h3ed-select");
    [
        ["edgy", "Edgy / Untouchable (Checkmate)"],
        ["luxury", "High-Fashion Luxury (Maison)"],
        ["streetwear", "Streetwear Drop (Hype / Spec)"],
        ["fragrance", "Fragrance / Beauty (Sensory)"],
        ["tech", "Industrial / Speed (Redline)"],
        ["kpop_mv", "K-Pop Editorial Teaser (Stage)"],
        ["kpop_karaoke", "K-Pop Karaoke MV (Syllable Subs)"],
        ["perfume_ad", "Commercial: Luxury Perfume"],
        ["jewelry_bling", "Commercial: Jewelry / Diamond Bling"],
        ["sneaker_drop", "Commercial: Sneaker Launch"],
        ["surveillance_street", "Commercial: CCTV / Thermal Street"],
        ["tech_keynote", "Commercial: Tech Keynote"],
        ["beverage_pour", "Commercial: Beverage / Cafe Pour"],
        ["beauty_skin", "Commercial: Beauty / Skincare"],
        ["watch_jewelry", "Commercial: Watch / Jewelry Macro"],
        ["fashion_morph", "Commercial: Zero-Cut Wardrobe Morph"],
        ["surreal_concept", "Concept: Surreal / Tenet / 2D Hybrid"],
        ["super_apex", "★ Supercombo 20s: APEX Flagship"],
        ["super_bling", "★ Supercombo 20s: BLING Luxury"],
        ["super_cyber", "★ Supercombo 20s: CYBER Surveillance"],
        ["super_surreal", "★ Supercombo 20s: SURREAL Mind-Bender"],
        ["super_velocity", "★ Supercombo 20s: VELOCITY Motorsport"],
        ["super_noir", "★ Supercombo 20s: NOIR Midnight Cinema"],
        ["super_stage", "★ Supercombo 20s: STAGE Idol Karaoke"],
        ["super_aqua", "★ Supercombo 20s: AQUA Fresh Splash"],
    ].forEach(([v, l]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        toneSel.appendChild(o);
    });
    const langSel = el("select", "h3ed-select");
    LANGUAGES.forEach((lg) => {
        const o = document.createElement("option");
        o.value = lg.id; o.textContent = lg.label;
        langSel.appendChild(o);
    });
    function labeledField(lbl, control) {
        const wrap = el("div", "h3ed-field");
        wrap.append(el("label", "h3ed-mini-lbl", lbl), control);
        return wrap;
    }
    selGrid.append(
        labeledField("Vocal & Type Sync", vocalSel),
        labeledField("Non-Synth Beat Engine", beatSel),
        labeledField("Copy Tone (Slot-Fill)", toneSel),
        labeledField("Vocal Language (LLM)", langSel),
    );
    briefCard.appendChild(selGrid);

    // Guard checkboxes
    const guardRow = el("div", "h3ed-guards");
    guardRow.append(el("span", "h3ed-mini-lbl", "H3 Guards:"));
    const guardChks = {};
    [
        ["unisex", "Unisex"],
        ["noSynth", "Anti-Synth"],
        ["pureBgm", "Pure BGM (N/A)"],
        ["lipSync", "Lip-Sync Close-Ups"],
        ["intertitle", "1.2s Intertitle"],
    ].forEach(([k, lbl]) => {
        const l = el("label", "h3ed-chk");
        const inp = document.createElement("input");
        inp.type = "checkbox";
        inp.addEventListener("change", () => {
            state.guards[k] = inp.checked;
            saveState();
            renderPrompt();
        });
        l.append(inp, document.createTextNode(` ${lbl}`));
        guardChks[k] = inp;
        guardRow.appendChild(l);
    });
    briefCard.appendChild(guardRow);

    row1.append(castCard, briefCard);

    /* -- ROW 1.5: Master Audio, Dialogue Lines, Soundtrack & Voice Link --- */
    const audioCard = el("div", "h3ed-card h3ed-audio-card");
    const audioHead = el("div", "h3ed-card-head");
    const audioTitleWrap = el("div", "h3ed-row");
    audioTitleWrap.append(el("span", "h3ed-sec-title", "♪ AUDIO & MV LINK (2-WAY MEDIA SYNC)"));
    const audioActiveBadge = el("span", "h3ed-badge", "Model BGM");
    audioTitleWrap.appendChild(audioActiveBadge);

    const audioHeadRight = el("div", "h3ed-row");
    const masterDrivesLbl = el("label", "h3ed-chk");
    masterDrivesLbl.title = "When Master Audio is loaded: keep non_diegetic_music N/A and let your verbatim audio track drive MV lip-sync";
    const masterDrivesChk = document.createElement("input");
    masterDrivesChk.type = "checkbox";
    masterDrivesChk.addEventListener("change", () => {
        state.guards.masterDrivesMv = masterDrivesChk.checked;
        saveState();
        renderAudioStrip();
        renderPrompt();
    });
    masterDrivesLbl.append(masterDrivesChk, document.createTextNode(" Master Drives MV"));

    const demucsLbl = el("label", "h3ed-chk");
    demucsLbl.title = "Extract Demucs vocal stem from Master Audio for lip-sync while keeping full mix in delivered MP4 (dialogue_audio_file = auto:vocals)";
    const demucsChk = document.createElement("input");
    demucsChk.type = "checkbox";
    demucsChk.addEventListener("change", () => {
        const dlgW = widgetByName(node, "dialogue_audio_file");
        if (!dlgW) return;
        commitWidget(node, dlgW, demucsChk.checked ? "auto:vocals" : "");
        onRefsChanged?.();
        renderAudioStrip();
        renderPrompt();
        say(demucsChk.checked ? "Enabled Demucs vocals-only lip-sync driver (auto:vocals)." : "Disabled Demucs vocals-only driver.", "ok");
    });
    demucsLbl.append(demucsChk, document.createTextNode(" Vocals-Only Lip-Sync (Demucs)"));

    const openMediaBtn = button("→ Media / Waveform", "Jump to HTC Media tab for waveform scrubbing & fine trim", () => onOpenMedia?.(), "h3e-btn");
    if (!onOpenMedia) openMediaBtn.hidden = true;
    audioHeadRight.append(masterDrivesLbl, demucsLbl, openMediaBtn);
    audioHead.append(audioTitleWrap, audioHeadRight);
    audioCard.appendChild(audioHead);

    const audioGrid = el("div", "h3ed-audio-grid");
    const hiddenAudioUpload = document.createElement("input");
    hiddenAudioUpload.type = "file";
    hiddenAudioUpload.accept = "audio/*,.mp3,.wav,.flac,.ogg,.m4a,.aac";
    hiddenAudioUpload.hidden = true;
    audioCard.appendChild(hiddenAudioUpload);

    let uploadAudioWidget = "master_audio_file";
    hiddenAudioUpload.addEventListener("change", async () => {
        const file = hiddenAudioUpload.files?.[0];
        hiddenAudioUpload.value = "";
        if (!file) return;
        say(`Uploading ${file.name} to h3_refs…`, "hint");
        try {
            const fd = new FormData();
            fd.append("files", file, file.name);
            const r = await fetch(UPLOAD_URL, { method: "POST", body: fd });
            const j = await r.json().catch(() => ({}));
            const savedName = j?.files?.[0]?.name;
            if (!r.ok || !j?.ok || !savedName) throw new Error(j?.error || `Upload failed (${r.status})`);
            refreshMediaFiles?.();
            commitWidget(node, widgetByName(node, uploadAudioWidget), savedName);
            onRefsChanged?.();
            renderAudioStrip();
            renderPrompt();
            say(`Loaded ${savedName} into ${uploadAudioWidget}.`, "ok");
        } catch (err) {
            say(`Audio upload error: ${err.message}`, "error");
        }
    });

    function buildAudioSlot(widgetName, label, tip, withStartTrim = false) {
        const box = el("div", "h3ed-audio-slot");
        box.title = tip;
        const head = el("div", "h3ed-row-between");
        const titleEl = el("span", "h3ed-mini-lbl", label);
        const statePill = el("span", "h3ed-muted", "empty");
        head.append(titleEl, statePill);

        const row = el("div", "h3ed-row-tight");
        const sel = el("select", "h3ed-select h3ed-flex1");
        sel.addEventListener("change", () => {
            commitWidget(node, widgetByName(node, widgetName), sel.value);
            onRefsChanged?.();
            renderAudioStrip();
            renderPrompt();
        });
        const upBtn = button("Load", `Upload audio into ${label}`, () => {
            uploadAudioWidget = widgetName;
            hiddenAudioUpload.click();
        }, "h3e-btn");
        const clrBtn = button("×", `Clear ${label}`, () => {
            commitWidget(node, widgetByName(node, widgetName), "");
            onRefsChanged?.();
            renderAudioStrip();
            renderPrompt();
        }, "h3e-btn");
        row.append(sel, upBtn, clrBtn);

        let startInp = null;
        if (withStartTrim) {
            const trimRow = el("div", "h3ed-row-tight");
            trimRow.append(el("span", "h3ed-muted", "Start (s):"));
            startInp = el("input", "h3ed-input h3ed-num-sm");
            startInp.type = "number";
            startInp.min = "0";
            startInp.step = "0.5";
            startInp.title = "master_audio_start_s — where in the song this MV chain starts";
            startInp.addEventListener("change", () => {
                const v = Math.max(0, parseFloat(startInp.value) || 0);
                commitWidget(node, widgetByName(node, "master_audio_start_s"), v);
                onRefsChanged?.();
                renderAudioStrip();
            });
            trimRow.appendChild(startInp);
            box.append(head, row, trimRow);
        } else {
            box.append(head, row);
        }

        return { box, sel, statePill, clrBtn, startInp, widgetName };
    }

    const masterSlot = buildAudioSlot(
        "master_audio_file",
        "Master Audio (MV Track)",
        "Verbatim song/take driving the chain (delivered without VAE round trip)",
        true,
    );
    const dialogueSlot = buildAudioSlot(
        "dialogue_audio_file",
        "Dialogue Lines",
        "Timeline dialogue track (or auto:vocals when Demucs lip-sync is checked)",
        false,
    );
    const soundtrackSlot = buildAudioSlot(
        "soundtrack_file",
        "Soundtrack (Post-Mix)",
        "Background soundtrack mixed under the finished chain",
        false,
    );
    const voicesBox = el("div", "h3ed-audio-slot");
    voicesBox.append(el("span", "h3ed-mini-lbl", "Active Voice Refs (<Audio>)"));
    const voicesListEl = el("div", "h3ed-voices-list");
    voicesBox.appendChild(voicesListEl);

    audioGrid.append(masterSlot.box, dialogueSlot.box, soundtrackSlot.box, voicesBox);
    audioCard.appendChild(audioGrid);

    function currentAudioInfo() {
        const master = String(widgetByName(node, "master_audio_file")?.value || "").trim();
        const masterStart = Number(widgetByName(node, "master_audio_start_s")?.value || 0) || 0;
        const dialogue = String(widgetByName(node, "dialogue_audio_file")?.value || "").trim();
        const soundtrack = String(widgetByName(node, "soundtrack_file")?.value || "").trim();
        const voices = [];
        ["voice_file", "voice_2_file", "voice_3_file"].forEach((k, idx) => {
            const v = String(widgetByName(node, k)?.value || "").trim();
            if (v) voices.push(`V${idx + 1}: ${v}`);
        });
        const plan = readRefRows();
        (plan.refs || []).forEach((r, idx) => {
            if (String(r?.voice || "").trim()) voices.push(`Pic${idx + 1}: ${r.voice}`);
        });
        return {
            master,
            masterStart,
            dialogue,
            isDemucs: dialogue.toLowerCase() === "auto:vocals",
            soundtrack,
            voices,
        };
    }

    let cachedAudioFiles = [];

    function renderAudioStrip() {
        const info = currentAudioInfo();
        const audioFiles = cachedAudioFiles;

        function fillAudioSelect(slot, curVal, isAutoDemucs = false) {
            slot.sel.innerHTML = "";
            const blank = document.createElement("option");
            blank.value = ""; blank.textContent = "— none —";
            slot.sel.appendChild(blank);
            if (isAutoDemucs) {
                const ao = document.createElement("option");
                ao.value = "auto:vocals"; ao.textContent = "auto:vocals (Demucs stem)";
                ao.selected = true;
                slot.sel.appendChild(ao);
            }
            const opts = audioFiles.slice();
            if (curVal && !isAutoDemucs && !opts.includes(curVal)) opts.unshift(curVal);
            opts.forEach((f) => {
                const o = document.createElement("option");
                o.value = f; o.textContent = f;
                if (f === curVal) o.selected = true;
                slot.sel.appendChild(o);
            });
            slot.sel.disabled = isAutoDemucs;
            slot.clrBtn.disabled = !curVal;
            slot.box.classList.toggle("active", Boolean(curVal));
            slot.statePill.textContent = curVal
                ? (isAutoDemucs ? "Demucs stem" : (slot.widgetName === "master_audio_file" && info.masterStart > 0 ? `active @ ${info.masterStart}s` : "linked"))
                : "empty";
            if (slot.startInp) slot.startInp.value = String(info.masterStart || 0);
        }

        fillAudioSelect(masterSlot, info.master, false);
        fillAudioSelect(dialogueSlot, info.dialogue, info.isDemucs);
        fillAudioSelect(soundtrackSlot, info.soundtrack, false);

        masterDrivesChk.checked = Boolean(state.guards.masterDrivesMv);
        demucsChk.checked = info.isDemucs;
        demucsChk.disabled = !info.master;

        voicesListEl.innerHTML = "";
        if (info.voices.length) {
            info.voices.forEach((v) => voicesListEl.appendChild(el("span", "h3ed-voice-chip", `♪ ${v}`)));
        } else {
            voicesListEl.appendChild(el("span", "h3ed-muted", "None (Bible voices & Media Voice 1-3 show here)"));
        }

        const linkedParts = [];
        if (info.master) linkedParts.push(`Master: ${info.master}`);
        if (info.isDemucs) linkedParts.push("Demucs Vocals");
        else if (info.dialogue) linkedParts.push(`Dialogue: ${info.dialogue}`);
        if (info.soundtrack) linkedParts.push(`Soundtrack: ${info.soundtrack}`);
        audioActiveBadge.textContent = linkedParts.length ? linkedParts.join(" · ") : "Model BGM (No External Audio)";
        audioActiveBadge.classList.toggle("linked", linkedParts.length > 0);
    }

    function syncAudioFileList(list) {
        cachedAudioFiles = (Array.isArray(list) ? list : []).filter((f) => extKind(f) === "audio");
        renderAudioStrip();
    }

    if (!standalone) {
        onFilesChanged?.((list) => syncAudioFileList(list));
        try {
            Promise.resolve(listMediaFiles?.()).then(syncAudioFileList).catch(() => {});
        } catch (_) {}
    } else {
        audioCard.hidden = true;
        hopSel.hidden = true;
    }

    /* -- ROW 2: 4-Color Visual System Swatch Deck ------------------------- */
    const palCard = el("div", "h3ed-card");
    const palHead = el("div", "h3ed-card-head");
    const palTitleWrap = el("div", "h3ed-row");
    palTitleWrap.append(el("span", "h3ed-sec-title", "3. VISUAL SYSTEM (STRICT 4-COLOR LOCK)"));
    const palSummaryEl = el("span", "h3ed-muted", "");
    palTitleWrap.appendChild(palSummaryEl);
    const toggleCustomBtn = button("🎨 Customize 4 Swatches", "Pick custom 4-color hex values and edit H3 color descriptions", () => {
        customSwatchBar.hidden = !customSwatchBar.hidden;
    }, "h3e-btn");
    palHead.append(palTitleWrap, toggleCustomBtn);
    palCard.appendChild(palHead);

    const palGrid = el("div", "h3ed-pal-grid");
    palCard.appendChild(palGrid);

    const customSwatchBar = el("div", "h3ed-custom-bar");
    const swatchPickers = {};
    [
        ["bg1", "n1", "1. Paper / Base"],
        ["bg2", "n2", "2. Void / Ink"],
        ["bg3", "n3", "3. Light / Slam"],
        ["accent", "n4", "4. Hero Accent"],
    ].forEach(([hexKey, nameKey, lbl]) => {
        const box = el("div", "h3ed-swatch-edit");
        const colorInp = document.createElement("input");
        colorInp.type = "color";
        colorInp.className = "h3ed-color-inp";
        const right = el("div", "h3ed-flex1");
        const nameInp = el("input", "h3ed-input");
        colorInp.addEventListener("input", () => {
            state.paletteId = "custom";
            state.customColors[hexKey] = colorInp.value;
            const nat = hexToNaturalName(colorInp.value);
            state.customColors[nameKey] = nat;
            nameInp.value = nat;
            saveState();
            renderPalettes();
            renderStoryboard();
            renderPrompt();
        });
        nameInp.addEventListener("input", () => {
            state.paletteId = "custom";
            state.customColors[nameKey] = nameInp.value;
            saveState();
            updatePaletteSummary();
            renderPrompt();
        });
        right.append(el("div", "h3ed-mini-lbl", lbl), nameInp);
        box.append(colorInp, right);
        swatchPickers[hexKey] = { colorInp, nameInp };
        customSwatchBar.appendChild(box);
    });
    palCard.appendChild(customSwatchBar);

    /* -- ROW 3: Multi-Hop Campaign Chain ---------------------------------- */
    const hopBar = el("div", "h3ed-card h3ed-hopbar");
    hopBar.hidden = true;
    const hopLeft = el("div", "h3ed-row");
    hopLeft.append(el("span", "h3ed-sec-title", "CAMPAIGN CHAIN"));
    const hopTabsEl = el("div", "h3ed-row");
    hopLeft.appendChild(hopTabsEl);
    hopBar.append(hopLeft, el("span", "h3ed-muted", "4-Color swatch, aspect, duration & BPM stay locked across hops"));

    /* -- ROW 4: Visual Layout Deck + Collapsible Steering Dials ----------- */
    const deckCard = el("div", "h3ed-card");
    const deckHead = el("div", "h3ed-card-head");
    const deckLeft = el("div", "h3ed-row");
    deckLeft.append(el("span", "h3ed-sec-title", "4. VISUAL LAYOUT DECK"));

    const countCtrl = el("div", "h3ed-stepper");
    const minusBtn = button("−", "Remove one shot", () => setShotCount(activeShots().length - 1, true), "h3e-btn");
    const countReadout = el("span", "h3ed-count-num", "8");
    const plusBtn = button("+", "Add one shot", () => setShotCount(activeShots().length + 1, true), "h3e-btn");
    countCtrl.append(el("span", "h3ed-muted", "Shots:"), minusBtn, countReadout, plusBtn);
    [4, 6, 8, 10].forEach((n) => {
        countCtrl.appendChild(button(String(n), `Set ${n} cuts`, () => setShotCount(n, true), "h3e-btn"));
    });
    deckLeft.appendChild(countCtrl);

    const deckRight = el("div", "h3ed-row");
    const shuffleBtn = button("🔀 Shuffle Layouts", "Randomize non-finale shot layouts across verified templates", () => {
        const pool = LAYOUT_GROUPS.flatMap((g) => g.items.map((x) => x.id))
            .filter((id) => id !== "intertitle_black" && id !== "eyebar_finale");
        const shots = activeShots();
        shots.forEach((s, i) => {
            if (s.layout === "intertitle_black" || i === shots.length - 1) return;
            s.layout = pool[Math.floor(Math.random() * pool.length)];
        });
        saveState();
        renderStoryboard();
        renderPrompt();
    }, "h3e-btn");
    const dialsToggleBtn = button("🎛 Steering Dials", "Show/hide Performance & HTCSteeringDials controls", () => {
        dialsDrawer.hidden = !dialsDrawer.hidden;
    }, "h3e-btn");
    deckRight.append(shuffleBtn, dialsToggleBtn);
    deckHead.append(deckLeft, deckRight);
    deckCard.appendChild(deckHead);

    // Collapsible Steering Dials Drawer
    const dialsDrawer = el("div", "h3ed-dials-drawer");
    dialsDrawer.hidden = true;
    const dialReadouts = {};
    const dialRanges = {};
    ["motion", "energy", "life"].forEach((axis) => {
        const box = el("div", "h3ed-dial-box");
        const top = el("div", "h3ed-row-between");
        const lbl = el("span", "h3ed-mini-lbl", axis.toUpperCase());
        const ro = el("span", "h3ed-accent-txt", "");
        top.append(lbl, ro);
        const rng = document.createElement("input");
        rng.type = "range"; rng.min = "0"; rng.max = "4";
        rng.addEventListener("input", () => {
            state.dials[axis] = Number(rng.value);
            ro.textContent = PERF_LABELS[axis][state.dials[axis]];
            saveState();
        });
        box.append(top, rng);
        dialReadouts[axis] = ro;
        dialRanges[axis] = rng;
        dialsDrawer.appendChild(box);
    });

    const exprBox = el("div", "h3ed-dial-box");
    exprBox.append(el("span", "h3ed-mini-lbl", "EXPRESSION"));
    const exprSel = el("select", "h3ed-select");
    ["Fierce", "Cold / Detached", "Playful Smirk", "Hypnotic Calm"].forEach((v) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = v;
        exprSel.appendChild(o);
    });
    exprSel.addEventListener("change", () => {
        state.dials.expr = exprSel.value;
        saveState();
        renderPrompt();
    });
    exprBox.appendChild(exprSel);
    dialsDrawer.appendChild(exprBox);

    const steerActBox = el("div", "h3ed-dial-box h3ed-dial-sync");
    const scopeSel = el("select", "h3ed-select");
    [["blocks_0_24 (voice safe)", "Blocks 0–24 (Voice Safe)"], ["all_blocks", "All 50 Blocks"]].forEach(([v, l]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        scopeSel.appendChild(o);
    });
    scopeSel.addEventListener("change", () => { state.dials.scope = scopeSel.value; saveState(); });
    const syncSteerBtn = button("Sync → HTCSteeringDials", "Push current Motion / Energy / Life / Sound weights onto an upstream HTCSteeringDials node", syncSteeringNode, "h3e-btn");
    steerActBox.append(scopeSel, syncSteerBtn);
    dialsDrawer.appendChild(steerActBox);
    dialsDrawer.appendChild(buildStyleControls(el,
        () => state.dials.style || {},
        (m) => { state.dials.style = m; saveState(); },
        () => state.dials.steps || "all",
        (v) => { state.dials.steps = v; saveState(); }));
    deckCard.appendChild(dialsDrawer);

    const storyboardGrid = el("div", "h3ed-sb-grid");
    deckCard.appendChild(storyboardGrid);

    /* -- ROW 5: Live Assembled H3 Prompt & Direct HTC Actions ------------- */
    const outCard = el("div", "h3ed-card");
    const outHead = el("div", "h3ed-card-head");
    const outLeft = el("div", "h3ed-row");
    outLeft.append(el("span", "h3ed-sec-title", "5. LIVE ASSEMBLED H3 PROMPT (ZERO STRUCTURAL DRIFT)"));
    const statsEl = el("span", "h3ed-muted", "");
    outLeft.appendChild(statsEl);

    const outRight = el("div", "h3ed-row");
    const copyBtn = button("📋 Copy Prompt", "Copy assembled 6-section H3 prompt", () => {
        navigator.clipboard?.writeText(promptBox.value);
        say("Copied assembled H3 prompt to clipboard.", "ok");
    }, "h3e-btn");
    const acceptSimpleBtn = button(
        standalone ? "✓ Apply to PromptRig" : "✓ Accept → Simple (1 Hop)",
        standalone
            ? "Write this prompt into SandTie PromptRig output and sync duration & aspect"
            : "Write this prompt into Simple mode (chains = 1) and sync duration & aspect",
        acceptToSimple,
        "h3e-btn h3ed-btn-primary",
    );
    const sendCampaignBtn = button("→ Send Campaign to Script", "Write all campaign hops into SCRIPT (Shots mode) with hard_cut joins", sendCampaignToScript, "h3e-btn");
    if (standalone) sendCampaignBtn.hidden = true;
    outRight.append(copyBtn, acceptSimpleBtn, sendCampaignBtn);
    outHead.append(outLeft, outRight);

    const promptBox = el("textarea", "h3e-json h3ed-prompt-box");
    promptBox.rows = 12;
    promptBox.readOnly = true;
    outCard.append(outHead, promptBox);

    root.append(topBar, statusLine, row1, audioCard, palCard, hopBar, deckCard, outCard);

    /* -- Steering Node Sync ----------------------------------------------- */
    function syncSteeringNode() {
        const nodes = node.graph?._nodes || [];
        const stNode = nodes.find((n) => n?.type === "HTCSteeringDials" || n?.comfyClass === "HTCSteeringDials");
        if (!stNode) {
            say("No HTCSteeringDials node found in graph — add one before MODEL to push steering weights.", "hint");
            return;
        }
        const toW = (idx) => (Number(idx) - 2) * 0.5;
        const motV = toW(state.dials.motion);
        const enV = toW(state.dials.energy);
        const sndV = state.guards.pureBgm ? -1.0 : 0.0;
        const expV = state.dials.expr === "Fierce" ? 0.5 : (state.dials.expr === "Cold / Detached" ? -0.5 : 0.0);
        const pairs = [
            ["motion", motV],
            ["energy", enV],
            ["expression", expV],
            ["sound", sndV],
            ["scope", state.dials.scope],
        ];
        for (const [name, val] of pairs) {
            const w = stNode.widgets?.find((x) => x.name === name);
            if (!w) continue;
            w.value = val;
            try { w.callback?.(val, stNode.graph?.canvas, stNode); } catch (_) {}
        }
        stNode._htcSteeringPaint?.();
        stNode.graph?.setDirtyCanvas?.(true, true);
        const styleTxt = pushStyle(stNode, state.dials.style || {}, state.dials.steps || "all");
        stNode._htcSteeringPaint?.();
        say(`Synced HTCSteeringDials (Motion=${motV.toFixed(1)}, Energy=${enV.toFixed(1)}, Sound=${sndV.toFixed(1)}; ${styleTxt}).`, "ok");
    }

    /* -- LLM Auto-Cook ---------------------------------------------------- */
    async function runEditorialCook(allHops = false) {
        if (busy) return;
        busy = true;
        cookBtn.disabled = true;
        cookAllBtn.disabled = true;
        const hopList = allHops ? Array.from({ length: state.hops }, (_, i) => i + 1) : [state.activeHop];
        try {
            const pal = activeColors();
            for (const h of hopList) {
                say(`Cooking Hop ${h}/${state.hops} copy via local LLM…`, "hint");
                const shots = state.hopShots[h] || clone(PRESET_DECKS.edgy);
                const r = await fetch(EDITORIAL_COOK_URL, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        shot_count: shots.length,
                        layouts: shots.map((s) => s.layout),
                        brief: state.brief,
                        tone: state.tone,
                        language: state.language || "en",
                        cast_mode: state.castMode,
                        vocal_mode: state.vocalMode,
                        brand: state.brand,
                        cta: state.cta,
                        palette_name: pal.name,
                        hop_index: h,
                        hop_count: state.hops,
                        auto_wake: true,
                    }),
                });
                const j = await r.json().catch(() => ({}));
                if (!r.ok || !j?.ok || !Array.isArray(j.shots)) {
                    throw new Error(j?.error || `HTTP ${r.status}`);
                }
                shots.forEach((s, idx) => {
                    const cooked = j.shots[idx];
                    if (!cooked) return;
                    s.title = cooked.title || s.title;
                    s.bar = cooked.bar ?? s.bar;
                    s.delivery = cooked.delivery || s.delivery;
                });
                state.hopShots[h] = shots;
            }
            saveState();
            renderStoryboard();
            renderPrompt();
            say(`Cooked ${hopList.length > 1 ? `all ${hopList.length} hops` : `Hop ${state.activeHop}`} via local LLM.`, "ok");
        } catch (err) {
            say(`LLM Cook error: ${err.message} (tip: use "♻ Instant Deck" for 0-VRAM copy).`, "error");
        } finally {
            busy = false;
            cookBtn.disabled = false;
            cookAllBtn.disabled = false;
        }
    }

    function applyDeckCopyOnly(deck) {
        const shots = activeShots();
        shots.forEach((s, i) => {
            const src = deck[i % deck.length];
            s.title = src.title;
            s.bar = s.layout === "intertitle_black" ? "" : src.bar;
            s.delivery = s.layout === "intertitle_black" ? "" : src.delivery;
        });
    }

    function setShotCount(n, doRender = true) {
        const target = Math.max(3, Math.min(12, n));
        const shots = activeShots();
        while (shots.length > target) {
            shots.splice(Math.max(1, shots.length - 2), 1);
        }
        while (shots.length < target) {
            const extra = clone(EXTRA_SHOT_POOL[shots.length % EXTRA_SHOT_POOL.length]);
            if (state.castMode === "product_only") extra.lipsync = false;
            shots.splice(Math.max(1, shots.length - 2), 0, extra);
        }
        saveState();
        if (doRender) {
            renderStoryboard();
            renderPrompt();
        }
    }

    function moveShot(idx, dir) {
        const shots = activeShots();
        const target = idx + dir;
        if (target < 0 || target >= shots.length) return;
        const tmp = shots[idx];
        shots[idx] = shots[target];
        shots[target] = tmp;
        saveState();
        renderStoryboard();
        renderPrompt();
    }

    function removeShot(idx) {
        const shots = activeShots();
        if (shots.length <= 3) return;
        shots.splice(idx, 1);
        saveState();
        renderStoryboard();
        renderPrompt();
    }

    /* -- Per-Shot Subject Pool & Resolution ------------------------------- */
    function castSubjectSpecs() {
        if (state.castMode === "duo") {
            return [
                { idx: 0, short: "S1", tag: "<Subject 1>" },
                { idx: 1, short: "S2", tag: "<Subject 2>" },
            ];
        }
        if (state.castMode === "trio") {
            return [
                { idx: 0, short: "S1", tag: "<Subject 1>" },
                { idx: 1, short: "S2", tag: "<Subject 2>" },
                { idx: 2, short: "S3", tag: "<Subject 3>" },
            ];
        }
        if (state.castMode === "product") {
            return [
                { idx: 0, short: "Model", tag: "<Subject 1>" },
                { idx: 1, short: "Prod", tag: "<Object 1>" },
            ];
        }
        if (state.castMode === "product_only") {
            return [
                { idx: 0, short: "P1", tag: "<Object 1>" },
                { idx: 1, short: "P2", tag: "<Object 2>" },
                { idx: 2, short: "P3", tag: "<Object 3>" },
            ];
        }
        return [{ idx: 0, short: "S1", tag: "<Subject 1>" }];
    }

    function resolveShotIndices(shot, shotIdx) {
        const pool = castSubjectSpecs();
        if (pool.length <= 1) return [0];
        if (Array.isArray(shot.subjects) && shot.subjects.length) {
            const valid = shot.subjects.filter((n) => Number.isInteger(n) && n >= 0 && n < pool.length);
            if (valid.length) return valid;
        }
        // Smart Auto default per layout
        if (["white_slam", "quad_grid", "triptych_3", "eyebar_finale"].includes(shot.layout)) {
            return pool.map((p) => p.idx);
        }
        if (shot.layout === "dual_split") {
            return pool.length >= 2 ? [0, 1] : [0];
        }
        return [shotIdx % pool.length];
    }

    function joinTags(tags) {
        if (!tags.length) return "<Subject 1>";
        if (tags.length === 1) return tags[0];
        if (tags.length === 2) return `${tags[0]} and ${tags[1]}`;
        return `${tags.slice(0, -1).join(", ")}, and ${tags[tags.length - 1]}`;
    }

    /* -- Prompt Assembly (Pure Additive, 6-Section H3 Contract) ----------- */
    function assembleHopPrompt(hopNum) {
        const pal = activeColors();
        const shots = state.hopShots[hopNum] || activeShots();
        const times = computeTimestamps(shots, state.duration);
        const beatObj = BEATS.find((b) => b.id === state.beatId) || BEATS[0];
        const expr = String(state.dials.expr || "Fierce").toLowerCase();
        const isDuo = state.castMode === "duo";
        const isTrio = state.castMode === "trio";
        const isProd = state.castMode === "product";
        const isProdOnly = state.castMode === "product_only";
        const vocalMode = state.vocalMode;
        const pool = castSubjectSpecs();

        // Track exact shot appearances for accurate retention_analysis
        const appearances = new Map(pool.map((p) => [p.tag, []]));
        const resolvedPerShot = shots.map((s, i) => {
            if (s.layout === "intertitle_black" || s.layout === "barcode_scan") return [];
            const idxs = resolveShotIndices(s, i);
            const tags = idxs.map((n) => pool[n].tag);
            tags.forEach((t) => appearances.get(t)?.push(`[Shot ${i + 1}]`));
            return tags;
        });

        const allShotList = shots.map((_, i) => `[Shot ${i + 1}]`).join(", ");
        const appStr = (tag) => {
            const list = appearances.get(tag) || [];
            return list.length ? list.join(", ") : allShotList;
        };

        let subjDefs = "";
        let retLines = "";

        if (isProdOnly) {
            subjDefs = [
                "<Object 1> is the exact hero product seen in <Picture 1>, keeping full silhouette, material finish, logo detail, and colorways.",
                "<Object 2> is the alternate product angle or companion piece seen in <Picture 2>, preserving exact finish.",
                "<Object 3> is the packaging or macro detail seen in <Picture 3>, preserving exact materials.",
            ].join("\n");
            retLines = [
                `<Object 1> (appears in ${appStr("<Object 1>")}): fully_preserved - keeping exact product silhouette, finish, and colorways from <Picture 1>.`,
                `<Object 2> (appears in ${appStr("<Object 2>")}): fully_preserved - keeping exact alternate angle and material fidelity from <Picture 2>.`,
            ].join("\n");
        } else {
            const sd = ["<Subject 1> is the person seen in <Picture 1>, keeping full facial identity, hair, and outfit exactly as shown."];
            const rt = [`<Subject 1> (appears in ${appStr("<Subject 1>")}): fully_preserved - keeping exact facial features, hair, and outfit identity from <Picture 1>.`];
            if (isDuo || isTrio) {
                sd.push("<Subject 2> is the person seen in <Picture 2>, keeping full facial identity, hair, and outfit exactly as shown.");
                rt.push(`<Subject 2> (appears in ${appStr("<Subject 2>")}): fully_preserved - keeping exact facial features, hair, and outfit identity from <Picture 2>.`);
            }
            if (isTrio) {
                sd.push("<Subject 3> is the person seen in <Picture 3>, keeping full facial identity, hair, and outfit exactly as shown.");
                rt.push(`<Subject 3> (appears in ${appStr("<Subject 3>")}): fully_preserved - keeping exact facial features, hair, and outfit identity from <Picture 3>.`);
            }
            if (isProd) {
                sd.push("<Object 1> is the exact product seen in <Picture 2>, keeping full silhouette, material finish, and colorways exactly as shown.");
                rt.push(`<Object 1> (appears in ${appStr("<Object 1>")}): fully_preserved - keeping exact product silhouette and finish from <Picture 2>.`);
            }
            subjDefs = sd.join("\n");
            retLines = rt.join("\n");
        }

        const fxMap = {
            none: "",
            double_exp: " with a soft blurred dark double-exposure shadow echo trailing beside them",
            whip_pan: " snapping in off a razor-fast horizontal whip-pan blur",
            object_wipe: " revealed seamlessly as a foreground dark architectural pillar wipes across the lens",
            chalk_12fps: " accented by crisp hand-drawn 12fps chalk motion lines",
            gobo_sweep: " crossed by a moving architectural gobo shadow sweep",
            crimson_pop: ` with selective ${pal.n4} color pop against monochrome shadows`,
            zero_g: " suspended in crisp zero-gravity weightless poise",
        };

        const audioInfo = currentAudioInfo();
        const masterActive = Boolean(audioInfo.master) && Boolean(state.guards.masterDrivesMv);
        const soundtrackActive = Boolean(audioInfo.soundtrack) && !audioInfo.master;

        const shotLines = shots.map((s, i) => {
            const ts = times[i];
            const lead = i === 0 ? "Opens in" : `At ${ts[0]}00, hard cut to`;
            const shotTags = resolvedPerShot[i].length ? resolvedPerShot[i] : [pool[0].tag];
            const who = joinTags(shotTags);
            const castGroup = shotTags.length > 1
                ? (shotTags.length === 3
                    ? `ALL THREE ${joinTags(shotTags)} in a sharp editorial V-formation`
                    : `BOTH ${shotTags[0]} and ${shotTags[1]} side-by-side`)
                : (isProdOnly ? `${shotTags[0]} heroed dead-center on a sleek studio pedestal` : shotTags[0]);
            const fxText = fxMap[s.fx] || "";
            const hasHuman = shotTags.some((t) => t.startsWith("<Subject"));
            const wantsLip = hasHuman && !isProdOnly && state.guards.lipSync && s.lipsync;
            let vocalTail = "";
            if (s.layout !== "intertitle_black" && vocalMode !== "silent_type") {
                if (s.bar) {
                    const karaokeCue = vocalMode === "syllable_karaoke"
                        ? ` while oversized bold ${pal.n4} kinetic subtitles pop progressively left-to-right at the lower third syllable-by-syllable in exact frame sync with their lips to spell "${s.bar}"`
                        : "";
                    const deliv = vocalMode === "syllable_karaoke"
                        ? (s.delivery || "slow deliberate rhythmic vocal, crisp staccato syllables")
                        : (s.delivery || (isProdOnly ? "crisp commercial voiceover" : "sharp rhythmic rap"));
                    vocalTail = `${karaokeCue} ${wantsLip ? "facing straight into the lens with clear unmistakable lip movement: " : ""}<d>[${deliv}] ${s.bar}</d>`;
                } else if (masterActive && wantsLip) {
                    vocalTail = " facing straight into the lens lip-syncing crisply to the vocal track.";
                }
            }

            switch (s.layout) {
                case "intertitle_black":
                    return `[Shot ${i + 1}] At ${ts[0]}00, abrupt 1.2-second pure ${pal.n2} intertitle card with a single thin vertical ${pal.n3} film-scratch line on the right and giant ultra-condensed text reading "${s.title}" dead-center.`;
                case "fg_closeup":
                    return `[Shot ${i + 1}] ${lead} ${!hasHuman ? `a razor-sharp studio macro hero close-up of ${who} rotating cleanly under ${pal.n1} key light` : `an extreme tight close-up of ${who} in ${pal.n1} studio lighting with ${expr} presence`}${fxText}; giant bold ${pal.n3} foreground block letters reading "${s.title}" overlay across the frame.${vocalTail}`;
                case "void_backtype":
                    return `[Shot ${i + 1}] ${lead} a pure ${pal.n2} studio void with giant ${pal.n1} ultra-condensed letters reading "${s.title}" standing tall behind ${who}'s crisp silhouette${fxText}.${vocalTail}`;
                case "tilted_poster":
                    return `[Shot ${i + 1}] ${lead} a clean ${pal.n1} Swiss editorial poster layout with tiny micro-typography in the margins; centered at a slight tilt is a crisp bordered cutout photo window of ${who} beside stacked bold letters reading "${s.title}"${fxText}.${vocalTail}`;
                case "vertical_90":
                    return `[Shot ${i + 1}] ${lead} a ${pal.n1} vertical split frame: on the left sits ${who} in ${!hasHuman ? "crisp floating commercial lighting" : "a sleek unisex stance"}${fxText}, while colossal 90-degree rotated vertical ${pal.n2} typography reading "${s.title}" with motion-blur streaks fills the right half.${vocalTail}`;
                case "dual_split": {
                    const leftSubj = shotTags[0];
                    const rightSubj = shotTags[1] || `${shotTags[0]} in a sharp alternate three-quarter angle`;
                    return `[Shot ${i + 1}] ${lead} a symmetrical ${pal.n4} graphic frame bisected by a thick vertical ${pal.n2} stripe; twin live square windows flank the center stripe showing ${leftSubj} on the left and ${rightSubj} on the right while giant ${pal.n3} condensed text down the center slams "${s.title}".${vocalTail}`;
                }
                case "white_slam":
                    return `[Shot ${i + 1}] ${lead} a stark ${pal.n3} studio backdrop with giant double-stacked ${pal.n2} letters reading "${s.title}" filling the background behind ${castGroup}${!hasHuman ? "" : " leaning powerfully toward the lens"}${fxText}.${vocalTail}`;
                case "quad_grid":
                    return `[Shot ${i + 1}] ${lead} a razor-crisp 2x2 quad split-screen grid locked to ${pal.n1}, ${pal.n2}, and ${pal.n4}, displaying four simultaneous editorial angles of ${castGroup} snapping in sync beneath center-stamped type reading "${s.title}"${fxText}.${vocalTail}`;
                case "triptych_3": {
                    const tripText = shotTags.length === 3
                        ? `${shotTags[0]} (left), ${shotTags[1]} (center), and ${shotTags[2]} (right)`
                        : (shotTags.length === 2
                            ? `${shotTags[0]} (left), ${shotTags[1]} (center), and a tight detail of ${shotTags[0]} (right)`
                            : `three distinct tight/wide editorial angles of ${shotTags[0]}`);
                    return `[Shot ${i + 1}] ${lead} a bold 3-panel vertical editorial triptych framed in ${pal.n2}, pairing ${tripText} across ${pal.n1} and ${pal.n4} panels with stacked display type reading "${s.title}"${fxText}.${vocalTail}`;
                }
                case "polaroid_drop":
                    return `[Shot ${i + 1}] ${lead} a crisp white-bordered instant Polaroid print dropping onto a ${pal.n2} studio surface as the live editorial shot of ${who} moves inside the glossy print beneath bold type reading "${s.title}"${fxText}.${vocalTail}`;
                case "ecom_scroll":
                    return `[Shot ${i + 1}] ${lead} a clean interactive editorial storefront UI displaying ${who} in a live hero card as the page scrolls smoothly and flips from ${pal.n1} light mode to ${pal.n2} dark mode under headline "${s.title}"${fxText}.${vocalTail}`;
                case "marquee_ticker":
                    return `[Shot ${i + 1}] ${lead} a stark ${pal.n2} studio frame with ${who} poised center-frame; three stacked horizontal ${pal.n4} banner strips run behind ${who} with giant bold ${pal.n3} sans-serif marquee text reading "${s.title} • ${s.title} • ${s.title}" scrolling continuously left-to-right on top and bottom strips and right-to-left on the middle strip${fxText}.${vocalTail}`;
                case "contact_sheet":
                    return `[Shot ${i + 1}] ${lead} a flat overhead view of a glossy ${pal.n2} 35mm photographic contact sheet with crisp film-edge numbers and perforated sprocket holes showing a 2x3 grid of still editorial frames of ${who}; a bold glowing ${pal.n4} grease-pencil circle draws swiftly around one hero frame and the camera punches seamlessly straight into it as ${who} springs into crisp live photoreal motion beneath "${s.title}"${fxText}.${vocalTail}`;
                case "barcode_scan":
                    return `[Shot ${i + 1}] ${lead} an extreme macro close-up of a heavy matte ${pal.n2} luxury hang-tag hanging against ${pal.n1}, printed with crisp vertical ${pal.n3} barcode lines and bold text "${s.title}"; a razor-thin glowing ${pal.n4} optical scanner laser line sweeps briskly top-to-bottom across the barcode, flashing bright ${pal.n4} to trigger the next cut${fxText}.${vocalTail}`;
                case "pose_strobe_4":
                    return `[Shot ${i + 1}] ${lead} a dead-still locked camera framing ${who} center-frame against a seamless ${pal.n1} cyclorama with giant faint ${pal.n2} backdrop letters reading "${s.title}"; on four rapid snare hits, crisp instantaneous jump cuts snap ${who} cleanly through four distinct sharp editorial angles/poses with zero morphing between cuts${fxText}.${vocalTail}`;
                case "risograph_flash":
                    return `[Shot ${i + 1}] ${lead} a bold waist-up tracking shot of ${who} that snaps sharply mid-cut for 1.5 seconds into a stylized coarse 2-tone risograph halftone print made purely of ${pal.n2} ink dots over ${pal.n4} paper with bold ${pal.n3} text "${s.title}" stamped at top-left, keeping exact live motion in halftone before snapping cleanly back to razor-sharp photoreal${fxText}.${vocalTail}`;
                case "iris_pullout": {
                    const irisLead = !hasHuman
                        ? `a glossy chrome specular surface on ${who}`
                        : `${who}'s crisp dark eye and glossy iris`;
                    return `[Shot ${i + 1}] ${lead} an extreme macro close-up filling the frame with ${irisLead} reflecting glowing ${pal.n3} and ${pal.n4} studio light strips; the lens pulls smoothly and continuously backward in one unbroken optical zoom-out to reveal ${who} centered on ${pal.n1} with colossal ${pal.n2} condensed letters reading "${s.title}" spanning the background${fxText}.${vocalTail}`;
                }
                case "vinyl_treadmill":
                    return `[Shot ${i + 1}] ${lead} a macro side-angle of a spinning black vinyl turntable where miniature ${who} moves steadily counter-spin along the fast outer black grooves beneath giant ${pal.n4} backdrop letters reading "${s.title}"${fxText}.${vocalTail}`;
                case "print_popup":
                    return `[Shot ${i + 1}] ${lead} a flat ${pal.n1} editorial magazine spread that folds crisply upward into a live 3D pop-up stage featuring ${who} beneath giant headline type reading "${s.title}"${fxText}.${vocalTail}`;
                case "infinity_mirror":
                    return `[Shot ${i + 1}] ${lead} an architectural infinity-mirror tunnel lined with crisp ${pal.n4} edge lighting reflecting ${who} into deep symmetrical perspective beneath bold type reading "${s.title}"${fxText}.${vocalTail}`;
                case "zero_g_room":
                    return `[Shot ${i + 1}] ${lead} a stark minimalist studio room in ${pal.n1} and ${pal.n2} where ${who} floats effortlessly in crisp zero-gravity poise while giant type reading "${s.title}" anchors the background${fxText}.${vocalTail}`;
                case "projector_skin":
                    return `[Shot ${i + 1}] ${lead} a dark ${pal.n2} studio close-up where razor-sharp projected ${pal.n4} typography reading "${s.title}" wraps optically across ${who}${fxText}.${vocalTail}`;
                case "silhouette_dbl":
                    return `[Shot ${i + 1}] ${lead} a true in-body double-exposure silhouette where ${who}'s razor-sharp dark profile contour acts as a live moving mask against clean ${pal.n1}, filled vividly *inside* their body silhouette with drifting glowing ${pal.n4} embers, luminous light streaks, and kinetic studio motion beneath giant ${pal.n2} display type reading "${s.title}"${fxText}.${vocalTail}`;
                case "puddle_pullout":
                    return `[Shot ${i + 1}] ${lead} a razor-sharp reflection of ${who} in a dark mirror-like studio puddle that tilts seamlessly upward into the live full hero stance beneath giant type reading "${s.title}"${fxText}.${vocalTail}`;
                case "glass_undershot":
                    return `[Shot ${i + 1}] ${lead} a dramatic low-angle shot looking straight upward through a crystal-clear glass floor as ${who} commands the frame against ${pal.n1} and ${pal.n4} lighting beneath type reading "${s.title}"${fxText}.${vocalTail}`;
                case "crowd_timelapse":
                    return `[Shot ${i + 1}] ${lead} a locked wide editorial frame where ${who} holds dead-still in sharp focus while streaks of blurred monochrome passersby rush past in rapid timelapse beneath giant ${pal.n4} type reading "${s.title}"${fxText}.${vocalTail}`;
                case "bullet_arc_90":
                    return `[Shot ${i + 1}] ${lead} a crisp frozen forward-facing heroic pose of ${who} as the camera sweeps smoothly across a 90-degree front-hemisphere bullet-time arc against ${pal.n2} and ${pal.n4} studio light with bold type reading "${s.title}"${fxText}.${vocalTail}`;
                case "uv_blacklight":
                    return `[Shot ${i + 1}] ${lead} a deep velvety ultraviolet blacklight darkroom close-up of ${who}; vivid glowing fluorescent ${pal.n4} UV paint streaks shimmer brightly across their skin and fingertips against indigo-violet shadow beneath crisp ${pal.n3} text "${s.title}"${fxText}.${vocalTail}`;
                case "laser_cage":
                    return `[Shot ${i + 1}] ${lead} a pitch-black studio filled with fine swirling haze sliced by razor-thin geometric planes of glowing ${pal.n4} volumetric laser light scanning smoothly across ${who}'s contour like a glowing 3D topographic light-sculpture beneath bold condensed text "${s.title}"${fxText}.${vocalTail}`;
                case "sheer_curtain":
                    return `[Shot ${i + 1}] ${lead} a floor-to-ceiling translucent white sheer linen curtain backlit by blazing warm golden light casting ${who}'s sculptural dark silhouette against the drape, before ${who} sweeps the sheer cloth cleanly aside into razor-sharp golden focus beneath crisp ${pal.n1} text "${s.title}"${fxText}.${vocalTail}`;
                case "foggy_glass_wipe":
                    return `[Shot ${i + 1}] ${lead} a tight front close-up shooting through a misty steam-fogged glass pane covered in fine water beads softening ${who} behind the condensation; a hand wipes one smooth clean horizontal streak across the glass, snapping ${who}'s sharp eyes into crystal-clear focus through the wiped window beneath bold ${pal.n3} text "${s.title}"${fxText}.${vocalTail}`;
                case "prism_bling":
                    return `[Shot ${i + 1}] ${lead} a glamorous studio close-up of ${who} against ${pal.n2} as a real faceted crystal prism rotates beside the lens, refracting studio spotlights into shimmering rainbow spectral flares and dancing diamond bokeh glints drifting across ${who} beneath bold ${pal.n3} text "${s.title}"${fxText}.${vocalTail}`;
                case "underwater_caustic":
                    return `[Shot ${i + 1}] ${lead} a luminous studio portrait of ${who} bathed in rippling underwater liquid-caustic light webs dancing cleanly across their frame while sparkling slow-motion silver air bubbles and fine water-surface light glints drift upward beneath giant ${pal.n4} condensed text "${s.title}"${fxText}.${vocalTail}`;
                case "liquid_ribbon_1000fps":
                    return `[Shot ${i + 1}] ${lead} a 1000fps slow-motion hero shot of ${who} against ${pal.n2} as a gleaming continuous ribbon of molten ${pal.n4} liquid and suspended specular droplets arcs gracefully in a circular orbit around ${who} without touching their face beneath giant ${pal.n1} condensed text "${s.title}"${fxText}.${vocalTail}`;
                case "kaleidoscope_6":
                    return `[Shot ${i + 1}] ${lead} a crisp symmetrical 6-way hexagonal crystal mirror-prism frame where ${who} holds dead-center in sharp focus while six beveled glass mirror facets around the edges reflect crisp geometric kaleidoscopic echoes and ${pal.n4} studio light beneath bold ${pal.n3} text "${s.title}"${fxText}.${vocalTail}`;
                case "rain_car_window":
                    return `[Shot ${i + 1}] ${lead} an intimate nocturnal cinema shot looking into a sleek dark luxury car cabin through a rain-beaded side window as glowing ${pal.n4} city streetlight bokeh glides continuously across the wet glass over ${who}'s sharp illuminated profile beneath crisp ${pal.n3} text "${s.title}"${fxText}.${vocalTail}`;
                case "chrome_wipe":
                    return `[Shot ${i + 1}] ${lead} a stark ${pal.n2} graphic card stamped with giant ${pal.n4} text "${s.title}" that is instantaneously wiped cleanly away left-to-right by a thick reflective wave of molten liquid chrome silver revealing ${who} poised sharp against ${pal.n1}${fxText}.${vocalTail}`;
                case "flatbed_scan":
                    return `[Shot ${i + 1}] ${lead} an overhead close-up looking straight down through a glass flatbed scanner plate at ${who} on ${pal.n2}; a blinding razor-thin ${pal.n4} scanner light bar glides steadily top-to-bottom across ${who}, illuminating crisp high-contrast texture with subtle vertical scan-line echo trails beneath "${s.title}"${fxText}.${vocalTail}`;
                case "thermal_flir":
                    return `[Shot ${i + 1}] ${lead} a live full-frame FLIR thermal infrared camera shot of ${who} turning powerfully toward the lens: the cold background glows deep pitch-indigo while ${who} radiates vivid glowing infrared-orange, amber, and hot-white thermal heat-map contours with a crisp right-edge thermal scale and bold text "${s.title}"${fxText}.${vocalTail}`;
                case "cctv_fisheye":
                    return `[Shot ${i + 1}] ${lead} a high-angle wide fisheye security-camera view mounted in the upper corner of a minimalist studio corridor with crisp white CCTV corner HUD overlays ("CAM-04", blinking red "REC" dot, viewfinder brackets) framing ${who} striding briskly toward the lens beneath "${s.title}"${fxText}.${vocalTail}`;
                case "mirror_shatter":
                    return `[Shot ${i + 1}] ${lead} a sleek dark reflective mirror pane showing ${who} that bursts outward in completely silent, crisp slow-motion crystal shards glinting with ${pal.n4} studio light as the camera pushes cleanly through the floating glass straight into a razor-sharp hero shot of ${who} against ${pal.n1} with giant ${pal.n2} text "${s.title}"${fxText}.${vocalTail}`;
                case "led_billboard":
                    return `[Shot ${i + 1}] ${lead} a full-frame crisp editorial close-up of ${who} beneath bold ${pal.n3} text "${s.title}" that pulls rapidly backward in one unbroken aerial zoom-out, revealing the live shot playing across a colossal curved corner LED billboard towering over a rain-slicked midnight Tokyo-style intersection${fxText}.${vocalTail}`;
                case "neon_finger_ribbon":
                    return `[Shot ${i + 1}] ${lead} a razor-sharp tight close-up of ${who} in moody cinematic lighting raising one index finger glowing blinding neon ${pal.n4}, sweeping their glowing fingertip smoothly across the front of their eyes in mid-air to paint a translucent floating ribbon of luminous ${pal.n4} light-trail hovering cleanly in front of their sharp face beneath "${s.title}"${fxText}.${vocalTail}`;
                case "anamorphic_popout":
                    return `[Shot ${i + 1}] ${lead} a crisp thick ${pal.n3} floating 3D gallery frame border centered against ${pal.n2} with ${who} recessed cleanly inside; ${who} leans boldly forward and reaches physically out past the glowing frame edge into foreground 3D space casting a real shadow onto the border beneath bold ${pal.n4} text "${s.title}"${fxText}.${vocalTail}`;
                case "cad_blueprint":
                    return `[Shot ${i + 1}] ${lead} a waist-up shot of ${who} on ${pal.n2} swept cleanly left-to-right by a glowing ${pal.n4} vertical laser line: everything right of the line renders as a luminous technical CAD wireframe blueprint with geometric ticks, while everything left snaps into razor-sharp photoreal ${who} beneath bold ${pal.n3} text "${s.title}"${fxText}.${vocalTail}`;
                case "origami_fold":
                    return `[Shot ${i + 1}] ${lead} a glossy full-bleed editorial print of ${who} on ${pal.n1} that physically creases along crisp diagonal origami cardstock fold lines, unfolding rapidly outward in 3D space to reveal live photoreal ${who} stepping forward in a sharp power stance beneath giant ${pal.n4} letters "${s.title}"${fxText}.${vocalTail}`;
                case "fingersnap_morph":
                    return `[Shot ${i + 1}] ${lead} a continuous unbroken locked-camera shot of ${who} against ${pal.n1} who raises one hand and snaps their fingers sharply—with zero camera cut, an instant luminous ${pal.n4} light flash flips the studio to dramatic ${pal.n2} lighting and seamlessly transforms their outfit into sleek tailored evening wear while keeping ${who}'s exact face and hair 100% locked beneath "${s.title}"${fxText}.${vocalTail}`;
                case "mixed_media_2d":
                    return `[Shot ${i + 1}] ${lead} a sunlit mixed-media live-action frame keeping ${who} 100% photoreal while a playful flat 2D hand-drawn cel-shaded cartoon mascot with thick black ink outlines and 12fps animation hops beside ${who} and interacts physically with them beneath bold ${pal.n4} text "${s.title}"${fxText}.${vocalTail}`;
                case "tenet_reverse":
                    return `[Shot ${i + 1}] ${lead} a moody cinematic street shot with split-time entropy: ${who} walks smoothly forward at normal natural speed while thousands of shimmering raindrops and ${pal.n4} petals lift strictly upward off the wet ground into the sky in reverse time beneath giant ${pal.n3} text "${s.title}"${fxText}.${vocalTail}`;
                default: {
                    const parts = String(s.title || "").split("->").map((x) => x.trim());
                    const backWord = parts[0] || "BOW DOWN";
                    const baseFront = parts[1] || "GAME OVER";
                    const frontWord = state.stampBrand && state.brand
                        ? `${state.brand}${state.cta ? ` · ${state.cta}` : ""}`
                        : baseFront;
                    return `[Shot ${i + 1}] ${lead} ${!hasHuman ? `a pristine hero packshot close-up of ${who}` : `an intimate close-up of ${who}`} on ${pal.n1} with giant ${pal.n2} condensed text reading "${backWord}" behind them, then giant ${pal.n2} condensed letters reading "${frontWord}" slam boldly across the foreground ${!hasHuman ? "center frame as studio light glides cleanly across the product finish" : "in front of their eyes as they hold a decisive closed-mouth glare"} through ${ts[1]}.${vocalTail}`;
                }
            }
        }).join("\n");

        const hopTag = state.hops > 1 ? ` [Campaign Hop ${hopNum}/${state.hops}]` : "";
        return [
            "subject_definitions:",
            subjDefs,
            "",
            "summary:",
            `[reference generation]${hopTag} High-impact ${state.aspect} editorial graphic-design commercial spot (${state.duration}s, ${shots.length} cuts) in the ${pal.name} visual system (${pal.promptDesc}), driven by beat-locked hard cuts and giant ultra-condensed typography.`,
            "",
            "retention_analysis:",
            retLines,
            "",
            "detailed_description:",
            `Cohesive ${state.aspect} high-fashion graphic-design commercial locked strictly to ${pal.promptDesc}, driven by razor-sharp beat-locked hard cuts and giant ultra-condensed sans-serif typography.`,
            "",
            shotLines,
            "",
            "overall_soundscape:",
            (state.guards.pureBgm || masterActive || soundtrackActive) ? "N/A" : "Subtle crisp studio room tone and clean rhythmic editorial impact accents",
            "",
            "non_diegetic_music:",
            masterActive ? "N/A" : beatObj.text,
        ].join("\n");
    }

    function syncAspectAndDuration() {
        const aspW = widgetByName(node, "aspect") || widgetByName(node, "aspect_ratio");
        if (aspW) {
            const aspAliases = {
                "3:4": ["3:4", "3:4 portrait"],
                "9:16": ["9:16", "9:16 portrait"],
                "16:9": ["16:9", "16:9 landscape"],
            };
            const aspVal = matchWidgetOption(aspW, aspAliases[state.aspect] || [state.aspect]);
            if (aspVal !== null) commitWidget(node, aspW, aspVal);
        }
        const durW = widgetByName(node, "duration");
        if (durW) {
            const dStr = String(state.duration);
            const durVal = matchWidgetOption(durW, [`${dStr} s`, `${dStr}s`, dStr]);
            if (durVal !== null) commitWidget(node, durW, durVal);
        }
    }

    function clearStaleSwap() {
        const swW = widgetByName(node, "swap_script");
        const srW = widgetByName(node, "swap_refs");
        if (swW && String(swW.value || "").trim()) commitWidget(node, swW, "");
        if (srW && String(srW.value || "").trim()) commitWidget(node, srW, "");
    }

    function acceptToSimple() {
        const text = assembleHopPrompt(state.activeHop);
        syncAspectAndDuration();
        if (standalone || onAcceptPrompt) {
            onAcceptPrompt?.(text, { aspect: state.aspect, duration: state.duration });
            say(`Applied Editorial spot to PromptRig (${state.aspect}, ${state.duration}s). Ready to Queue!`, "ok");
            return;
        }
        node.properties ??= {};
        const planW = widgetByName(node, "shot_plan");
        if (planW && String(planW.value || "").trim()) {
            node.properties[BACKUP_PROP] = String(planW.value);
            commitWidget(node, planW, "");
        }
        clearStaleSwap();
        node.properties[MODE_PROP] = "simple";
        commitWidget(node, widgetByName(node, "prompt"), text);
        commitWidget(node, widgetByName(node, "chains"), "1");
        onWritten?.(text, { mode: "simple" });
        say(`Accepted Hop ${state.activeHop} into Simple mode (chains = 1, ${state.aspect}, ${state.duration}s). Ready to Queue!`, "ok");
    }

    function sendCampaignToScript() {
        const durW = widgetByName(node, "duration");
        const durVal = durW
            ? matchWidgetOption(durW, [`${state.duration} s`, `${state.duration}s`, String(state.duration)])
            : `${state.duration} s`;
        const outShots = [];
        for (let h = 1; h <= state.hops; h++) {
            const full = assembleHopPrompt(h);
            const mDesc = full.match(/detailed_description:[ \t]*\n([\s\S]*?)(?=\noverall_soundscape:|$)/i);
            const beatBody = mDesc ? mDesc[1].trim() : full;
            const beatObj = BEATS.find((b) => b.id === state.beatId) || BEATS[0];
            outShots.push({
                id: `s${h}`,
                beat: `${beatBody}\n\nMusic: ${beatObj.text}`,
                directives: h === 1 ? {} : { join: "hard_cut" },
                duration: durVal,
            });
        }
        const nextJson = JSON.stringify({ shots: outShots }, null, 2);
        node.properties ??= {};
        delete node.properties[BACKUP_PROP];
        node.properties[MODE_PROP] = "shots";
        clearStaleSwap();
        syncAspectAndDuration();
        commitWidget(node, widgetByName(node, "shot_plan"), nextJson);
        onWritten?.(nextJson, { mode: "shots", hopIndex: 0 });
        say(`Sent ${state.hops}-hop Editorial Campaign to SCRIPT (Shots mode, hard_cut joins, ${state.aspect}).`, "ok");
    }

    /* -- Rendering Helpers ------------------------------------------------ */
    function renderCastMode() {
        for (const [id, btn] of castModeBtns.entries()) {
            btn.classList.toggle("active", id === state.castMode);
        }
    }

    function renderRefSlots() {
        refSlotsWrap.innerHTML = "";
        const plan = readRefRows();
        const refs = plan.refs || [];
        const mode = state.castMode;
        const slotMeta = [
            { role: mode === "product_only" ? "Hero Prod" : (mode === "solo" || mode === "product" ? "Talent" : "Talent 1"), badge: mode === "product_only" ? "PR1" : "S1", active: true },
            { role: mode === "product_only" ? "Angle 2" : (mode === "product" ? "Product" : (mode === "duo" || mode === "trio" ? "Talent 2" : "Optional")), badge: mode === "product_only" ? "PR2" : (mode === "product" ? "PR" : "S2"), active: mode !== "solo" },
            { role: mode === "product_only" ? "Detail/Box" : (mode === "trio" ? "Talent 3" : "Optional"), badge: mode === "product_only" ? "PR3" : "S3", active: mode === "trio" || mode === "product_only" },
        ];

        slotMeta.forEach((meta, idx) => {
            const row = refs[idx];
            const card = el("div", `h3ed-slot${meta.active ? "" : " dim"}`);
            const head = el("div", "h3ed-row-between");
            head.append(el("span", "h3ed-accent-txt", `<Pic ${idx + 1}>`), el("span", "h3ed-muted", meta.role));
            const prev = el("div", "h3ed-slot-prev");
            if (row?.file) {
                const img = document.createElement("img");
                img.src = thumbSrcFor(row.file);
                img.alt = row.tag || row.file;
                img.onerror = () => { img.src = viewUrl(row.file); };
                const nm = el("span", "h3ed-slot-fname", row.tag ? `@${row.tag}` : row.file);
                prev.append(img, nm);
                if (row.voice) {
                    prev.appendChild(el("span", "h3ed-slot-voice", `♪ ${row.voice}`));
                }
            } else {
                prev.append(el("div", "h3ed-slot-badge", meta.badge), el("span", "h3ed-muted", `Drop Ref ${idx + 1}`));
            }
            prev.onclick = () => openBibleForSlot(idx);

            const acts = el("div", "h3ed-slot-acts");
            acts.append(
                button("Bible", `Pick <Pic ${idx + 1}> from Reference Bible`, () => openBibleForSlot(idx), "h3e-btn"),
                button("Load", `Upload image into <Pic ${idx + 1}>`, () => { uploadTargetSlot = idx; hiddenUpload.click(); }, "h3e-btn"),
            );
            if (row?.file) {
                acts.append(button("×", `Clear <Pic ${idx + 1}>`, () => writeRefSlot(idx, null), "h3e-btn"));
            }
            card.append(head, prev, acts);
            refSlotsWrap.appendChild(card);
        });

        // Slot 4: Brand / CTA End Card
        const brandSlot = el("div", "h3ed-slot");
        const bHead = el("div", "h3ed-row-between");
        bHead.append(el("span", "h3ed-mini-lbl", "Brand"), el("span", "h3ed-muted", "End Card"));
        const bBox = el("div", "h3ed-brand-box");
        const bInp = el("input", "h3ed-input");
        bInp.value = state.brand;
        bInp.placeholder = "Brand / Title";
        bInp.addEventListener("input", () => { state.brand = bInp.value; saveState(); renderPrompt(); });
        const cInp = el("input", "h3ed-input");
        cInp.value = state.cta;
        cInp.placeholder = "Micro CTA";
        cInp.addEventListener("input", () => { state.cta = cInp.value; saveState(); renderPrompt(); });
        bBox.append(bInp, cInp);
        const stampLbl = el("label", "h3ed-chk");
        const stampChk = document.createElement("input");
        stampChk.type = "checkbox";
        stampChk.checked = state.stampBrand;
        stampChk.addEventListener("change", () => { state.stampBrand = stampChk.checked; saveState(); renderPrompt(); });
        stampLbl.append(stampChk, document.createTextNode(" Stamp End"));
        brandSlot.append(bHead, bBox, stampLbl);
        refSlotsWrap.appendChild(brandSlot);
    }

    function updatePaletteSummary() {
        const c = activeColors();
        palSummaryEl.textContent = `${c.name} — ${c.promptDesc}`;
    }

    function renderPalettes() {
        palGrid.innerHTML = "";
        PALETTES.forEach((p) => {
            const btn = el("button", `h3ed-pal-card${p.id === state.paletteId ? " active" : ""}`);
            btn.type = "button";
            const dots = el("div", "h3ed-dots");
            [p.bg1, p.bg2, p.bg3, p.accent].forEach((hex) => {
                const d = el("span", "h3ed-dot");
                d.style.background = hex;
                dots.appendChild(d);
            });
            btn.append(dots, el("div", "h3ed-pal-name", p.name));
            btn.onclick = () => {
                state.paletteId = p.id;
                state.customColors = { bg1: p.bg1, bg2: p.bg2, bg3: p.bg3, accent: p.accent, n1: p.n1, n2: p.n2, n3: p.n3, n4: p.n4 };
                saveState();
                syncCustomSwatchInputs();
                renderPalettes();
                renderStoryboard();
                renderPrompt();
            };
            palGrid.appendChild(btn);
        });
        updatePaletteSummary();
    }

    function syncCustomSwatchInputs() {
        const c = state.customColors;
        [["bg1", "n1"], ["bg2", "n2"], ["bg3", "n3"], ["accent", "n4"]].forEach(([hk, nk]) => {
            swatchPickers[hk].colorInp.value = c[hk];
            swatchPickers[hk].nameInp.value = c[nk];
        });
    }

    function renderHopTabs() {
        hopBar.hidden = state.hops <= 1;
        cookAllBtn.hidden = state.hops <= 1;
        hopTabsEl.innerHTML = "";
        const names = ["Hop 1 · Hook", "Hop 2 · Escalation", "Hop 3 · Finale"];
        for (let h = 1; h <= state.hops; h++) {
            const b = button(names[h - 1], `Edit Campaign Hop ${h}`, () => {
                state.activeHop = h;
                saveState();
                renderHopTabs();
                renderStoryboard();
                renderPrompt();
            }, `h3e-btn${h === state.activeHop ? " h3ed-btn-primary" : ""}`);
            hopTabsEl.appendChild(b);
        }
    }

    function buildMiniPreview(shot, idx, pal) {
        const box = el("div", `h3ed-prev ar-${state.aspect.replace(":", "-")}`);
        const pool = castSubjectSpecs();
        const idxs = resolveShotIndices(shot, idx);
        const subj = idxs.map((n) => pool[n]?.short || "S1").join("+");
        const title = String(shot.title || "TITLE").toUpperCase();

        if (shot.layout === "fg_closeup") {
            box.style.background = pal.bg1;
            box.innerHTML = `<div class="h3ed-prev-oval" style="background:${pal.bg2}"></div><div class="h3ed-prev-big" style="color:${pal.bg3};-webkit-text-stroke:1px ${pal.bg2}">${title.replace(" / ", "<br>")}</div><span class="h3ed-prev-tag" style="color:${pal.textOn1}">${subj}</span>`;
        } else if (shot.layout === "void_backtype") {
            box.style.background = pal.bg2;
            box.innerHTML = `<div class="h3ed-prev-mid" style="color:${pal.bg1}">${title}</div><div class="h3ed-prev-sil" style="background:${pal.bg2};border-color:${pal.accent}"></div><span class="h3ed-prev-tag" style="color:${pal.textOn2}">${subj}</span>`;
        } else if (shot.layout === "tilted_poster") {
            box.style.background = pal.bg1;
            box.style.color = pal.textOn1;
            box.innerHTML = `<div class="h3ed-prev-micro">SWISS · 01</div><div class="h3ed-prev-tilt" style="border-color:${pal.bg2};background:${pal.bg3};color:${pal.textOn3}">${subj}</div><div class="h3ed-prev-sub">${title}</div>`;
        } else if (shot.layout === "vertical_90") {
            box.style.background = pal.bg1;
            box.style.color = pal.textOn1;
            box.innerHTML = `<div class="h3ed-prev-vsplit"><div class="h3ed-prev-vsil" style="background:${pal.bg2}"></div><div class="h3ed-prev-vtype">${title}</div></div><span class="h3ed-prev-tag" style="color:${pal.textOn1}">${subj}</span>`;
        } else if (shot.layout === "dual_split") {
            box.style.background = pal.accent;
            const lSubj = pool[idxs[0]]?.short || "S1";
            const rSubj = pool[idxs[1]]?.short || lSubj;
            box.innerHTML = `<div class="h3ed-prev-dual"><div class="h3ed-prev-win" style="background:${pal.bg1};color:${pal.textOn1};border-color:${pal.bg2}">${lSubj}</div><div class="h3ed-prev-bar" style="background:${pal.bg2};color:${pal.textOn2}">${title.replace(" / ", "<br>")}</div><div class="h3ed-prev-win" style="background:${pal.bg1};color:${pal.textOn1};border-color:${pal.bg2}">${rSubj}</div></div>`;
        } else if (shot.layout === "white_slam") {
            box.style.background = pal.bg3;
            box.style.color = pal.textOn3;
            box.innerHTML = `<div class="h3ed-prev-sub">${title}<br>${title}</div><div class="h3ed-prev-sil" style="background:${pal.bg2}"></div><span class="h3ed-prev-tag" style="color:${pal.textOn3}">${subj}</span>`;
        } else if (shot.layout === "intertitle_black") {
            box.style.background = pal.bg2;
            box.style.color = pal.textOn2;
            box.innerHTML = `<div class="h3ed-prev-scratch" style="background:${pal.bg3}"></div><div class="h3ed-prev-sub">${title}</div>`;
        } else if (shot.layout === "eyebar_finale") {
            const parts = title.split("->").map((x) => x.trim());
            box.style.background = pal.bg1;
            box.style.color = pal.textOn1;
            box.innerHTML = `<div class="h3ed-prev-back">${parts[0] || "BACK"}</div><div class="h3ed-prev-eyebar" style="background:${pal.bg2};color:${pal.textOn2}">${parts[1] || "FINALE"}</div>`;
        } else if (shot.layout === "quad_grid") {
            box.style.background = pal.bg2;
            box.innerHTML = `<div class="h3ed-prev-quad"><span style="background:${pal.bg1};color:${pal.textOn1}">${pool[idxs[0]]?.short || "1"}</span><span style="background:${pal.accent};color:${pal.textOnAcc}">${pool[idxs[1] ?? idxs[0]]?.short || "2"}</span><span style="background:${pal.bg3};color:${pal.textOn3}">${pool[idxs[2] ?? idxs[0]]?.short || "3"}</span><span style="background:${pal.bg1};color:${pal.textOn1}">${pool[idxs[3] ?? idxs[0]]?.short || "4"}</span></div>`;
        } else if (shot.layout === "triptych_3") {
            box.style.background = pal.bg2;
            const tLabs = [pool[idxs[0]]?.short || "L", pool[idxs[1] ?? idxs[0]]?.short || "C", pool[idxs[2] ?? idxs[0]]?.short || "R"];
            box.innerHTML = `<div class="h3ed-prev-trip"><span style="background:${pal.bg1};color:${pal.textOn1}">${tLabs[0]}</span><span style="background:${pal.accent};color:${pal.textOnAcc}">${tLabs[1]}</span><span style="background:${pal.bg3};color:${pal.textOn3}">${tLabs[2]}</span></div>`;
        } else if (shot.layout === "marquee_ticker") {
            box.style.background = pal.bg2;
            box.innerHTML = `<div class="h3ed-prev-marquee"><span style="background:${pal.accent};color:${pal.textOnAcc}">${title} • ${title}</span><span style="background:${pal.accent};color:${pal.textOnAcc};opacity:.8">${title} • ${title}</span><span style="background:${pal.accent};color:${pal.textOnAcc}">${title} • ${title}</span></div><span class="h3ed-prev-tag" style="color:${pal.textOn2}">${subj}</span>`;
        } else if (shot.layout === "contact_sheet") {
            box.style.background = pal.bg2;
            box.innerHTML = `<div class="h3ed-prev-sheet"><span style="background:${pal.bg1}"></span><span style="background:${pal.bg1};outline:2px solid ${pal.accent}"></span><span style="background:${pal.bg1}"></span><span style="background:${pal.bg1}"></span><span style="background:${pal.bg1}"></span><span style="background:${pal.bg1}"></span></div><div class="h3ed-prev-micro" style="color:${pal.accent}">35MM</div>`;
        } else if (shot.layout === "barcode_scan") {
            box.style.background = pal.bg2;
            box.innerHTML = `<div class="h3ed-prev-barcode" style="border-color:${pal.bg3}"><i></i><i></i><i></i><i></i><i></i><b style="background:${pal.accent}"></b></div><div class="h3ed-prev-micro" style="color:${pal.textOn2}">${title}</div>`;
        } else if (shot.layout === "pose_strobe_4") {
            box.style.background = pal.bg1;
            box.style.color = pal.textOn1;
            box.innerHTML = `<div class="h3ed-prev-sub">4× STROBE</div><div class="h3ed-prev-micro">${subj}</div>`;
        } else if (shot.layout === "risograph_flash") {
            box.style.background = pal.accent;
            box.style.color = pal.textOnAcc;
            box.innerHTML = `<div class="h3ed-prev-sub">RISO<br>${title}</div><span class="h3ed-prev-tag" style="color:${pal.textOnAcc}">${subj}</span>`;
        } else if (shot.layout === "iris_pullout") {
            box.style.background = pal.bg2;
            box.innerHTML = `<div class="h3ed-prev-disc" style="background:${pal.bg1};border-color:${pal.accent}"><span style="background:${pal.bg2}"></span></div><div class="h3ed-prev-micro" style="color:${pal.textOn2}">IRIS</div>`;
        } else if (shot.layout === "vinyl_treadmill") {
            box.style.background = pal.bg1;
            box.style.color = pal.textOn1;
            box.innerHTML = `<div class="h3ed-prev-disc" style="background:${pal.bg2};border-color:${pal.accent}"><span style="background:${pal.bg1}"></span></div><div class="h3ed-prev-micro">33 RPM</div>`;
        } else {
            box.style.background = pal.bg2;
            box.style.color = pal.textOn2;
            box.innerHTML = `<div class="h3ed-prev-ring" style="border-color:${pal.accent}">${subj}</div><div class="h3ed-prev-sub" style="color:${pal.accent}">${title}</div>`;
        }
        return box;
    }

    function renderStoryboard() {
        const shots = activeShots();
        const pal = activeColors();
        const times = computeTimestamps(shots, state.duration);
        countReadout.textContent = String(shots.length);
        storyboardGrid.innerHTML = "";

        shots.forEach((shot, i) => {
            const card = el("div", "h3ed-shot-card");
            const head = el("div", "h3ed-row-between");
            const left = el("div", "h3ed-row");
            left.append(el("span", "h3ed-accent-txt", `Shot ${i + 1}`), el("span", "h3ed-muted", `${times[i][0]}–${times[i][1].slice(0, 7)}`));
            const right = el("div", "h3ed-row-tight");
            right.append(
                button("←", "Move left", () => moveShot(i, -1), "h3ed-mini-btn"),
                button("→", "Move right", () => moveShot(i, 1), "h3ed-mini-btn"),
                button("×", "Remove shot", () => removeShot(i), "h3ed-mini-btn"),
            );
            head.append(left, right);

            const body = el("div", "h3ed-shot-body");
            const prev = buildMiniPreview(shot, i, pal);

            const ctrls = el("div", "h3ed-shot-ctrls");
            const laySel = el("select", "h3ed-select");
            LAYOUT_GROUPS.forEach((g) => {
                const og = document.createElement("optgroup");
                og.label = g.group;
                g.items.forEach((it) => {
                    const o = document.createElement("option");
                    o.value = it.id; o.textContent = it.label;
                    if (it.id === shot.layout) o.selected = true;
                    og.appendChild(o);
                });
                laySel.appendChild(og);
            });
            laySel.addEventListener("change", () => {
                shot.layout = laySel.value;
                saveState();
                renderStoryboard();
                renderPrompt();
            });

            const titleInp = el("input", "h3ed-input h3ed-mono-bold");
            titleInp.value = shot.title || "";
            titleInp.placeholder = "BIG TYPE";
            titleInp.addEventListener("input", () => {
                shot.title = titleInp.value;
                saveState();
                renderPrompt();
            });
            titleInp.addEventListener("change", () => renderStoryboard());

            const fxSel = el("select", "h3ed-select");
            FX_SPICES.forEach((f) => {
                const o = document.createElement("option");
                o.value = f.id; o.textContent = f.label;
                if (f.id === shot.fx) o.selected = true;
                fxSel.appendChild(o);
            });
            fxSel.addEventListener("change", () => {
                shot.fx = fxSel.value;
                saveState();
                renderPrompt();
            });

            ctrls.append(laySel, titleInp, fxSel);

            const isInter = shot.layout === "intertitle_black";
            const isNoCast = isInter || shot.layout === "barcode_scan";
            const pool = castSubjectSpecs();
            if (!isNoCast && pool.length > 1) {
                const subjBar = el("div", "h3ed-subj-pills");
                const isAuto = !Array.isArray(shot.subjects) || !shot.subjects.length;
                const autoBtn = el("button", `h3ed-subj-pill${isAuto ? " active" : ""}`, "Auto");
                autoBtn.type = "button";
                autoBtn.title = "Auto-assign subjects for this shot";
                autoBtn.onclick = () => {
                    shot.subjects = null;
                    saveState();
                    renderStoryboard();
                    renderPrompt();
                };
                subjBar.appendChild(autoBtn);

                pool.forEach((p) => {
                    const active = !isAuto && shot.subjects.includes(p.idx);
                    const b = el("button", `h3ed-subj-pill${active ? " active" : ""}`, p.short);
                    b.type = "button";
                    b.title = `Toggle ${p.tag} in Shot ${i + 1}`;
                    b.onclick = () => {
                        const cur = Array.isArray(shot.subjects) ? shot.subjects.slice() : [];
                        const pos = cur.indexOf(p.idx);
                        if (pos >= 0) cur.splice(pos, 1);
                        else cur.push(p.idx);
                        cur.sort((a, b2) => a - b2);
                        shot.subjects = cur.length ? cur : null;
                        saveState();
                        renderStoryboard();
                        renderPrompt();
                    };
                    subjBar.appendChild(b);
                });

                const allSelected = !isAuto && shot.subjects.length === pool.length;
                const allBtn = el("button", `h3ed-subj-pill${allSelected ? " active" : ""}`, pool.length === 2 ? "Both" : "All");
                allBtn.type = "button";
                allBtn.title = "Include all active refs in this shot";
                allBtn.onclick = () => {
                    shot.subjects = pool.map((p) => p.idx);
                    saveState();
                    renderStoryboard();
                    renderPrompt();
                };
                subjBar.appendChild(allBtn);
                ctrls.appendChild(subjBar);
            }

            if (!isInter && state.vocalMode !== "silent_type") {
                if (state.castMode === "product_only") {
                    ctrls.append(el("span", "h3ed-muted", "VO Sync (Product)"));
                } else {
                    const lsLbl = el("label", "h3ed-chk");
                    const lsChk = document.createElement("input");
                    lsChk.type = "checkbox";
                    lsChk.checked = Boolean(shot.lipsync);
                    lsChk.addEventListener("change", () => {
                        shot.lipsync = lsChk.checked;
                        saveState();
                        renderPrompt();
                    });
                    lsLbl.append(lsChk, document.createTextNode(" Lip-Sync"));
                    ctrls.appendChild(lsLbl);
                }
            } else {
                ctrls.append(el("span", "h3ed-muted", isInter ? "Reset Card" : "Silent Beat Cut"));
            }

            body.append(prev, ctrls);
            card.append(head, body);

            if (!isInter && state.vocalMode !== "silent_type") {
                const barInp = el("input", "h3ed-input");
                barInp.value = shot.bar || "";
                barInp.placeholder = "Vocal bar synced 1:1 with BIG TYPE…";
                barInp.addEventListener("input", () => {
                    shot.bar = barInp.value;
                    saveState();
                    renderPrompt();
                });
                card.appendChild(barInp);
            }

            storyboardGrid.appendChild(card);
        });
    }

    function renderPrompt() {
        const full = assembleHopPrompt(state.activeHop);
        promptBox.value = full;
        const words = full.trim().split(/\s+/).length;
        const pal = activeColors();
        const shots = activeShots();
        statsEl.textContent = `${words} words · ${shots.length} cuts · ${pal.name}`;
        badgeEl.textContent = `${state.aspect} · ${state.duration}s · ${shots.length} Cuts · ${state.hops} Hop${state.hops > 1 ? "s" : ""}`;
    }

    function syncFormControls() {
        aspectSel.value = state.aspect;
        durSel.value = String(state.duration);
        hopSel.value = String(state.hops);
        briefInput.value = state.brief;
        vocalSel.value = state.vocalMode;
        beatSel.value = state.beatId;
        toneSel.value = state.tone;
        langSel.value = state.language || "en";
        Object.entries(guardChks).forEach(([k, inp]) => { inp.checked = Boolean(state.guards[k]); });
        ["motion", "energy", "life"].forEach((axis) => {
            dialRanges[axis].value = String(state.dials[axis]);
            dialReadouts[axis].textContent = PERF_LABELS[axis][state.dials[axis]];
        });
        exprSel.value = state.dials.expr;
        scopeSel.value = state.dials.scope;
        syncCustomSwatchInputs();
    }

    function renderAll() {
        syncFormControls();
        renderCastMode();
        renderRefSlots();
        renderAudioStrip();
        renderPalettes();
        renderHopTabs();
        renderStoryboard();
        renderPrompt();
    }

    /* -- Control Events --------------------------------------------------- */
    aspectSel.addEventListener("change", () => { state.aspect = aspectSel.value; saveState(); renderStoryboard(); renderPrompt(); });
    durSel.addEventListener("change", () => { state.duration = Number(durSel.value); saveState(); renderStoryboard(); renderPrompt(); });
    hopSel.addEventListener("change", () => {
        state.hops = Number(hopSel.value);
        if (state.activeHop > state.hops) state.activeHop = state.hops;
        saveState();
        renderHopTabs();
        renderStoryboard();
        renderPrompt();
    });
    briefInput.addEventListener("input", () => { state.brief = briefInput.value; saveState(); });
    vocalSel.addEventListener("change", () => { state.vocalMode = vocalSel.value; saveState(); renderStoryboard(); renderPrompt(); });
    beatSel.addEventListener("change", () => { state.beatId = beatSel.value; saveState(); renderPrompt(); });
    langSel.addEventListener("change", () => { state.language = langSel.value; saveState(); });
    toneSel.addEventListener("change", () => {
        state.tone = toneSel.value;
        const targetLen = activeShots().length;
        state.hopShots[state.activeHop] = clone(PRESET_DECKS[state.tone] || PRESET_DECKS.edgy);
        if (state.castMode === "product_only") state.hopShots[state.activeHop].forEach((s) => { s.lipsync = false; });
        setShotCount(targetLen, true);
    });

    loadState();
    renderAll();

    return {
        root,
        render: () => {
            renderRefSlots();
            renderAudioStrip();
            renderPrompt();
        },
    };
}
