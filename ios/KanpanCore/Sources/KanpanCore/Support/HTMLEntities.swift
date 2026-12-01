import Foundation

/// 还原 HTML 实体，按 Python 的 html.unescape 的规则：数字实体（&#12288; &#x3000;）、命名实体（&amp; &nbsp;），
/// 少数老式实体可以不带分号（&amp &nbsp），认不出的原样保留。
///
/// Python 带着完整的 HTML5 实体表（两千多个）；这里收了 HTML 4 的全部 252 个（新闻里实际出现的都在其中），
/// 以及 HTML5 改了取值的 lang / rang 和几个大写别名。
enum HTMLEntities {
    private static let pattern = RE("&(#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\\t\\n\\f <&#;]{1,32};?)")

    static func unescape(_ s: String) -> String {
        guard s.contains("&") else { return s }
        let ns = s as NSString
        var out = ""
        var last = 0
        for m in pattern.regex.matches(in: s, range: NSRange(location: 0, length: ns.length)) {
            out += ns.substring(with: NSRange(location: last, length: m.range.location - last))
            out += replace(ns.substring(with: m.range(at: 1)))
            last = m.range.location + m.range.length
        }
        out += ns.substring(from: last)
        return out
    }

    private static func replace(_ s: String) -> String {
        if s.hasPrefix("#") {
            let hex = s.dropFirst().first.map { $0 == "x" || $0 == "X" } ?? false
            var digits = String(s.dropFirst(hex ? 2 : 1))
            while digits.hasSuffix(";") { digits.removeLast() }
            let trimmed = digits.drop { $0 == "0" }
            let num: UInt32
            if trimmed.count > 8 {
                num = 0x110000                            // 太大，按超出范围处理
            } else {
                num = UInt32(trimmed.isEmpty ? "0" : String(trimmed), radix: hex ? 16 : 10).map { Swift.min($0, 0x110000) } ?? 0x110000
            }
            if let mapped = invalidCharrefs[num] { return mapped }
            if (0xD800...0xDFFF).contains(num) || num > 0x10FFFF { return "\u{FFFD}" }
            if isInvalidCodepoint(num) { return "" }
            return String(Unicode.Scalar(num).map(Character.init) ?? "\u{FFFD}")
        }
        if let hit = named[s] { return hit }
        // 找最长的、能匹配的老式实体名（不带分号的那些）
        let chars = Array(s)
        var x = chars.count - 1
        while x > 1 {
            if let hit = named[String(chars[0..<x])] { return hit + String(chars[x...]) }
            x -= 1
        }
        return "&" + s
    }

    private static func isInvalidCodepoint(_ n: UInt32) -> Bool {
        if (0x1...0x8).contains(n) || (0xE...0x1F).contains(n) || (0x7F...0x9F).contains(n) || (0xFDD0...0xFDEF).contains(n) {
            return true
        }
        if n == 0xB { return true }
        return (n & 0xFFFE) == 0xFFFE && n <= 0x10FFFF
    }

    private static let invalidCharrefs: [UInt32: String] = [
        0x00: "\u{FFFD}", 0x0D: "\r", 0x80: "\u{20AC}", 0x81: "\u{81}", 0x82: "\u{201A}", 0x83: "\u{0192}",
        0x84: "\u{201E}", 0x85: "\u{2026}", 0x86: "\u{2020}", 0x87: "\u{2021}", 0x88: "\u{02C6}", 0x89: "\u{2030}",
        0x8A: "\u{0160}", 0x8B: "\u{2039}", 0x8C: "\u{0152}", 0x8D: "\u{8D}", 0x8E: "\u{017D}", 0x8F: "\u{8F}",
        0x90: "\u{90}", 0x91: "\u{2018}", 0x92: "\u{2019}", 0x93: "\u{201C}", 0x94: "\u{201D}", 0x95: "\u{2022}",
        0x96: "\u{2013}", 0x97: "\u{2014}", 0x98: "\u{02DC}", 0x99: "\u{2122}", 0x9A: "\u{0161}", 0x9B: "\u{203A}",
        0x9C: "\u{0153}", 0x9D: "\u{9D}", 0x9E: "\u{017E}", 0x9F: "\u{0178}",
    ]

    /// 名字 -> 字符。键带分号的是正规写法；不带分号的是 HTML5 也认的老式写法。
    private static let named: [String: String] = {
        // 不带分号也认的老式实体（Latin-1 那一批，加上 amp lt gt quot 和它们的大写）
        let legacy: [(String, UInt32)] = [
            ("nbsp", 160), ("iexcl", 161), ("cent", 162), ("pound", 163), ("curren", 164), ("yen", 165), ("brvbar", 166),
            ("sect", 167), ("uml", 168), ("copy", 169), ("ordf", 170), ("laquo", 171), ("not", 172), ("shy", 173),
            ("reg", 174), ("macr", 175), ("deg", 176), ("plusmn", 177), ("sup2", 178), ("sup3", 179), ("acute", 180),
            ("micro", 181), ("para", 182), ("middot", 183), ("cedil", 184), ("sup1", 185), ("ordm", 186), ("raquo", 187),
            ("frac14", 188), ("frac12", 189), ("frac34", 190), ("iquest", 191), ("Agrave", 192), ("Aacute", 193),
            ("Acirc", 194), ("Atilde", 195), ("Auml", 196), ("Aring", 197), ("AElig", 198), ("Ccedil", 199),
            ("Egrave", 200), ("Eacute", 201), ("Ecirc", 202), ("Euml", 203), ("Igrave", 204), ("Iacute", 205),
            ("Icirc", 206), ("Iuml", 207), ("ETH", 208), ("Ntilde", 209), ("Ograve", 210), ("Oacute", 211),
            ("Ocirc", 212), ("Otilde", 213), ("Ouml", 214), ("times", 215), ("Oslash", 216), ("Ugrave", 217),
            ("Uacute", 218), ("Ucirc", 219), ("Uuml", 220), ("Yacute", 221), ("THORN", 222), ("szlig", 223),
            ("agrave", 224), ("aacute", 225), ("acirc", 226), ("atilde", 227), ("auml", 228), ("aring", 229),
            ("aelig", 230), ("ccedil", 231), ("egrave", 232), ("eacute", 233), ("ecirc", 234), ("euml", 235),
            ("igrave", 236), ("iacute", 237), ("icirc", 238), ("iuml", 239), ("eth", 240), ("ntilde", 241),
            ("ograve", 242), ("oacute", 243), ("ocirc", 244), ("otilde", 245), ("ouml", 246), ("divide", 247),
            ("oslash", 248), ("ugrave", 249), ("uacute", 250), ("ucirc", 251), ("uuml", 252), ("yacute", 253),
            ("thorn", 254), ("yuml", 255),
            ("quot", 34), ("amp", 38), ("lt", 60), ("gt", 62), ("QUOT", 34), ("AMP", 38), ("LT", 60), ("GT", 62),
            ("COPY", 169), ("REG", 174),
        ]
        // 只认带分号的
        let modern: [(String, UInt32)] = [
            ("apos", 39), ("OElig", 338), ("oelig", 339), ("Scaron", 352), ("scaron", 353), ("Yuml", 376),
            ("circ", 710), ("tilde", 732), ("ensp", 8194), ("emsp", 8195), ("thinsp", 8201), ("zwnj", 8204),
            ("zwj", 8205), ("lrm", 8206), ("rlm", 8207), ("ndash", 8211), ("mdash", 8212), ("lsquo", 8216),
            ("rsquo", 8217), ("sbquo", 8218), ("ldquo", 8220), ("rdquo", 8221), ("bdquo", 8222), ("dagger", 8224),
            ("Dagger", 8225), ("permil", 8240), ("lsaquo", 8249), ("rsaquo", 8250), ("euro", 8364), ("fnof", 402),
            ("Alpha", 913), ("Beta", 914), ("Gamma", 915), ("Delta", 916), ("Epsilon", 917), ("Zeta", 918), ("Eta", 919),
            ("Theta", 920), ("Iota", 921), ("Kappa", 922), ("Lambda", 923), ("Mu", 924), ("Nu", 925), ("Xi", 926),
            ("Omicron", 927), ("Pi", 928), ("Rho", 929), ("Sigma", 931), ("Tau", 932), ("Upsilon", 933), ("Phi", 934),
            ("Chi", 935), ("Psi", 936), ("Omega", 937), ("alpha", 945), ("beta", 946), ("gamma", 947), ("delta", 948),
            ("epsilon", 949), ("zeta", 950), ("eta", 951), ("theta", 952), ("iota", 953), ("kappa", 954),
            ("lambda", 955), ("mu", 956), ("nu", 957), ("xi", 958), ("omicron", 959), ("pi", 960), ("rho", 961),
            ("sigmaf", 962), ("sigma", 963), ("tau", 964), ("upsilon", 965), ("phi", 966), ("chi", 967), ("psi", 968),
            ("omega", 969), ("thetasym", 977), ("upsih", 978), ("piv", 982), ("bull", 8226), ("hellip", 8230),
            ("prime", 8242), ("Prime", 8243), ("oline", 8254), ("frasl", 8260), ("weierp", 8472), ("image", 8465),
            ("real", 8476), ("trade", 8482), ("alefsym", 8501), ("larr", 8592), ("uarr", 8593), ("rarr", 8594),
            ("darr", 8595), ("harr", 8596), ("crarr", 8629), ("lArr", 8656), ("uArr", 8657), ("rArr", 8658),
            ("dArr", 8659), ("hArr", 8660), ("forall", 8704), ("part", 8706), ("exist", 8707), ("empty", 8709),
            ("nabla", 8711), ("isin", 8712), ("notin", 8713), ("ni", 8715), ("prod", 8719), ("sum", 8721),
            ("minus", 8722), ("lowast", 8727), ("radic", 8730), ("prop", 8733), ("infin", 8734), ("ang", 8736),
            ("and", 8743), ("or", 8744), ("cap", 8745), ("cup", 8746), ("int", 8747), ("there4", 8756), ("sim", 8764),
            ("cong", 8773), ("asymp", 8776), ("ne", 8800), ("equiv", 8801), ("le", 8804), ("ge", 8805), ("sub", 8834),
            ("sup", 8835), ("nsub", 8836), ("sube", 8838), ("supe", 8839), ("oplus", 8853), ("otimes", 8855),
            ("perp", 8869), ("sdot", 8901), ("lceil", 8968), ("rceil", 8969), ("lfloor", 8970), ("rfloor", 8971),
            ("lang", 0x27E8), ("rang", 0x27E9), ("loz", 9674), ("spades", 9824), ("clubs", 9827), ("hearts", 9829),
            ("diams", 9830),
        ]
        var table: [String: String] = [:]
        for (name, code) in legacy {
            let c = String(Character(Unicode.Scalar(code)!))
            table[name] = c
            table[name + ";"] = c
        }
        for (name, code) in modern { table[name + ";"] = String(Character(Unicode.Scalar(code)!)) }
        return table
    }()
}
