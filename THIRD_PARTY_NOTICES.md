# 第三方说明

[Public Suffix List](src/flowcraft/browser/public_suffix_list.dat) 用于核对网页访问的站点范围。该文件保留原始版权说明和 [Mozilla Public License 2.0](https://mozilla.org/MPL/2.0/)，不适用项目的 MIT 许可证。

- 来源为 [publicsuffix.org](https://publicsuffix.org/list/public_suffix_list.dat)。
- 快照版本为 `2026-11-24_13-07-21_UTC`，上游提交为 `5eac4012cdb4d8fee9613d6497d1739c72d858bb`。
- 直接随源码提供未修改的数据文件。Python 和前端依赖分别记录于 [uv.lock](uv.lock) 和 [package-lock.json](frontend/package-lock.json)。
