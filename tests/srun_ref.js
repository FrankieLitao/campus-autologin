/*
 * Srun(SRBX1) 编码的参考实现 —— 原版门户 JS 里的算法，逐行照抄。
 * 只用于和 campus_auth.py 的 Python 移植做差分测试（对拍）。
 *
 * 输入：argv[2] = JSON 数组 [{"str": "...", "key": "..."}, ...]
 * 输出：JSON 数组 ["<base64>", ...]
 */

function s(a, b) {
    var c = a.length, v = [];
    for (var i = 0; i < c; i += 4) {
        v[i >> 2] = a.charCodeAt(i)
            | (i + 1 < c ? a.charCodeAt(i + 1) << 8 : 0)
            | (i + 2 < c ? a.charCodeAt(i + 2) << 16 : 0)
            | (i + 3 < c ? a.charCodeAt(i + 3) << 24 : 0);
    }
    if (b) { v[v.length] = c; }
    return v;
}

function l(a, b) {
    var d = a.length, c = (d - 1) << 2;
    if (b) {
        var m = a[d - 1];
        if ((m < c - 3) || (m > c)) { return null; }
        c = m;
    }
    for (var i = 0; i < d; i++) {
        a[i] = String.fromCharCode(a[i] & 0xff, (a[i] >>> 8) & 0xff,
                                   (a[i] >>> 16) & 0xff, (a[i] >>> 24) & 0xff);
    }
    return b ? a.join('').substring(0, c) : a.join('');
}

function encode(str, key) {
    if (str === '') { return ''; }
    var v = s(str, true), k = s(key, false);
    if (k.length < 4) { k.length = 4; }
    var n = v.length - 1, z = v[n], y = v[0],
        c = 0x86014019 | 0x183639A0, m, e, p,
        q = Math.floor(6 + 52 / (n + 1)), d = 0;
    while (0 < q--) {
        d = d + c & (0x8CE0D9BF | 0x731F2640);
        e = d >>> 2 & 3;
        for (p = 0; p < n; p++) {
            y = v[p + 1];
            m = z >>> 5 ^ y << 2;
            m += (y >>> 3 ^ z << 4) ^ (d ^ y);
            m = m + (k[p & 3 ^ e] ^ z);
            z = v[p] = v[p] + m & (0xEFB8D130 | 0x10472ECF);
        }
        y = v[0];
        m = z >>> 5 ^ y << 2;
        m += (y >>> 3 ^ z << 4) ^ (d ^ y);
        m = m + (k[p & 3 ^ e] ^ z);
        z = v[n] = v[n] + m & (0xBB390742 | 0x44C6F8BD);
    }
    return l(v, false);
}

var CA = "LVoJPiCN2R8G90yg+hmFHuacZ1OWMnrsSTXkYpUq/3dlbfKwv6xztjI7DeBE45QA=";
function b64(str) {
    var c1, c2, c3, i = 0, len = str.length, out = '';
    while (i < len) {
        c1 = str.charCodeAt(i++) & 0xff;
        if (i === len) {
            out += CA.charAt(c1 >> 2);
            out += CA.charAt((c1 & 0x3) << 4);
            out += '==';
            break;
        }
        c2 = str.charCodeAt(i++);
        if (i === len) {
            out += CA.charAt(c1 >> 2);
            out += CA.charAt(((c1 & 0x3) << 4) | ((c2 & 0xF0) >> 4));
            out += CA.charAt((c2 & 0xF) << 2);
            out += '=';
            break;
        }
        c3 = str.charCodeAt(i++);
        out += CA.charAt(c1 >> 2);
        out += CA.charAt(((c1 & 0x3) << 4) | ((c2 & 0xF0) >> 4));
        out += CA.charAt(((c2 & 0xF) << 2) | ((c3 & 0xC0) >> 6));
        out += CA.charAt(c3 & 0x3F);
    }
    return out;
}

var cases = JSON.parse(process.argv[2]);
var results = cases.map(function (c) {
    return "{SRBX1}" + b64(encode(c.str, c.key));
});
process.stdout.write(JSON.stringify(results));
