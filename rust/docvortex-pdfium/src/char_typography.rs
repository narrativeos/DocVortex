//! 排版扩展专用的逐字符文本矩阵缩放与字体嵌入事实读取。
//!
//! 只为 `docvortex_typography` 物化层供数：矩阵缩放用于把未归一字号（PDFium 常返回
//! 1.0，缩放留在文本矩阵里）修正为真实 pt；嵌入判定按字体描述符证据缓存到文本对象；
//! 原始字体名字节供替代命中判定（非嵌入 + CJK 规则命中）。不拥有任何 PDFium 句柄。

use std::collections::HashMap;
use std::ffi::{c_float, c_int, c_ulong, c_void};

use super::{Fonts, ReadError};

/// PDFium FS_MATRIX 的六个 float 分量，与 pypdfium2 的 raw 绑定布局一致。
#[repr(C)]
#[derive(Default)]
struct Matrix {
    a: c_float,
    b: c_float,
    c: c_float,
    d: c_float,
    e: c_float,
    f: c_float,
}

/// 逐字符记录：(矩阵缩放, 嵌入判定, 本页字体原始名下标)。
/// 缩放为 None 表示矩阵缺失或退化，调用方回退 tight bbox 高度。
pub type TypographyRecord = (Option<f64>, Option<bool>, usize);

// 地址顺序与 Python 适配器 `_typography_symbols()` 的符号清单一致。
type MatrixFn = unsafe extern "system" fn(*mut c_void, c_int, *mut Matrix) -> c_int;
type TextObjectFn = unsafe extern "system" fn(*mut c_void, c_int) -> *mut c_void;
type ObjectFontFn = unsafe extern "system" fn(*mut c_void) -> *mut c_void;
type IsEmbeddedFn = unsafe extern "system" fn(*mut c_void) -> c_int;
type FontInfoFn =
    unsafe extern "system" fn(*mut c_void, c_int, *mut c_void, c_ulong, *mut c_int) -> c_ulong;

pub(crate) struct TypographyFunctions {
    matrix: MatrixFn,
    text_object: TextObjectFn,
    object_font: ObjectFontFn,
    is_embedded: IsEmbeddedFn,
    font_info: FontInfoFn,
}

/// 将宿主核验过的同库地址解包成具名函数。
///
/// # Safety
/// 每个地址须符合相应签名，且在整次读取期间保持有效。
unsafe fn from_addresses(addresses: &[usize]) -> Result<TypographyFunctions, ReadError> {
    let &[matrix, text_object, object_font, is_embedded, font_info] = addresses else {
        return Err(ReadError::InvalidInput(
            "invalid typography bridge arguments",
        ));
    };
    if addresses.contains(&0) {
        return Err(ReadError::InvalidInput(
            "invalid typography bridge arguments",
        ));
    }
    Ok(TypographyFunctions {
        matrix: std::mem::transmute::<usize, MatrixFn>(matrix),
        text_object: std::mem::transmute::<usize, TextObjectFn>(text_object),
        object_font: std::mem::transmute::<usize, ObjectFontFn>(object_font),
        is_embedded: std::mem::transmute::<usize, IsEmbeddedFn>(is_embedded),
        font_info: std::mem::transmute::<usize, FontInfoFn>(font_info),
    })
}

/// 从文本矩阵求面积缩放 |a·d − b·c| 的平方根；退化或非有限时返回 None。
#[inline]
fn matrix_scale(matrix: &Matrix) -> Option<f64> {
    let a = matrix.a as f64;
    let b = matrix.b as f64;
    let c = matrix.c as f64;
    let d = matrix.d as f64;
    let determinant = (a * d - b * c).abs();
    if !determinant.is_finite() || determinant < 1e-6 {
        return None;
    }
    Some(determinant.sqrt())
}

/// 在已核验 ABI 和页面锁内批量读取排版事实；返回的记录与字体表不含借用句柄。
///
/// # Safety
/// 调用方须验证五个函数 ABI，保持同库函数、文本页及 PDFium 锁存活并串行调用。
pub unsafe fn read_char_typography(
    addresses: Vec<usize>,
    handle: usize,
    count: usize,
) -> Result<(Vec<TypographyRecord>, Fonts), ReadError> {
    if handle == 0 || count > c_int::MAX as usize {
        return Err(ReadError::InvalidInput(
            "invalid PDFium typography arguments",
        ));
    }
    let functions = from_addresses(&addresses)?;
    let page = handle as *mut c_void;
    // 嵌入判定按文本对象地址缓存：同一对象只解析一次描述符证据。
    let mut embedded_cache: HashMap<usize, Option<bool>> = HashMap::new();
    let mut fonts: Fonts = Vec::new();
    let mut font_ids: HashMap<(Vec<u8>, i32), usize> = HashMap::new();
    let mut records = Vec::with_capacity(count);
    let mut font_buffer = [0u8; 256];
    let mut flags = 0;
    for index in 0..count {
        let i = index as c_int;
        let scale = {
            // 临时矩阵就地取址，循环外不再常驻可变绑定。
            let mut matrix = Matrix::default();
            let returned = (functions.matrix)(page, i, &mut matrix);
            if returned == 0 {
                None
            } else {
                matrix_scale(&matrix)
            }
        };
        let object = (functions.text_object)(page, i);
        let address = object as usize;
        let embedded = if object.is_null() {
            None
        } else if let Some(value) = embedded_cache.get(&address) {
            *value
        } else {
            let font = (functions.object_font)(object);
            let value = if font.is_null() {
                None
            } else {
                Some((functions.is_embedded)(font) != 0)
            };
            embedded_cache.insert(address, value);
            value
        };
        // 字体原始名与字符批读取共用同一缓冲策略：256 字节内联，超长再分配。
        // 标志位传真实地址而不是空指针：pdfium 对该输出参数不保证判空。
        let length =
            (functions.font_info)(page, i, font_buffer.as_mut_ptr().cast(), 256, &mut flags);
        let mut long_buffer = Vec::new();
        let bytes: &[u8] = if length > 256 {
            long_buffer
                .try_reserve_exact(length as usize)
                .map_err(|_| {
                    ReadError::Allocation("PDFium typography font buffer allocation failed")
                })?;
            long_buffer.resize(length as usize, 0u8);
            (functions.font_info)(page, i, long_buffer.as_mut_ptr().cast(), length, &mut flags);
            long_buffer.as_slice()
        } else if length > 0 {
            &font_buffer
        } else {
            &[]
        };
        let name = &bytes[..bytes.iter().position(|b| *b == 0).unwrap_or(bytes.len())];
        let key: (Vec<u8>, i32) = (name.to_vec(), 0);
        let font_id = match font_ids.get(&key) {
            Some(id) => *id,
            None => {
                let id = fonts.len();
                fonts.push((key.0.clone(), 0));
                font_ids.insert(key, id);
                id
            }
        };
        records.push((scale, embedded, font_id));
    }
    Ok((records, fonts))
}
