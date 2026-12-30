# SupEditor

Blu-ray PGS（`.sup`）的時間編輯器。用 Qt（PySide6）瀏覽每一條字幕的時間和畫面，並無損改時間。介面可在繁體中文與 English 之間切換。

字幕是點陣圖，不是文字。清單旁邊的預覽就是那一條的內容。

## 啟動

獨立執行檔是 `dist\SupEditor.exe`。雙擊它，或把 `.sup` 的「開啟檔案方式」指到這個 exe。檔案路徑會當成第一個參數直接打開。

從原始碼啟動：雙擊 `啟動.bat`，或 `python main.py`。需要 Python 3.14 與 PySide6（`pip install -r requirements.txt`）。

重新打包：

```
python -m PyInstaller --noconfirm --clean SupEditor.spec
```

語言在選單「語言」裡切換，選擇會記住。沒有選過時，跟著系統語系：中文系統用繁體中文，其他系統用 English。

## 無損是什麼意思

存檔時每個段落的圖（ODS）、調色盤（PDS）、座標（PCS/WDS）都原封不動寫回。改的只有 13-byte 段頭裡的 PTS 和 DTS（90 kHz，跟 BDSup2Sub 一樣）。

mkvmerge 讀的就是這個段頭時間，所以改完的 `.sup` 直接混進 MKV，時間就是改過的時間。

若兩條字幕黏在同一個時間點，而你把前一條的結束提前，程式會補一個沒有畫面的清除段（PCS + 空 WDS + END），下一條才不會被一起搬走。

## 可以做的事

- 看開始、結束、長度，以及字幕落在畫面的哪裡
- 改一條的開始或結束，或用 ±0.1 秒 / ±1 秒微調
- 全部平移，或從選取的那條往後平移
- 依幀率縮放時間（例如 23.976 → 25，時間乘上 23.976/25）
- 只看強制字幕
- 這一條或全部回到開啟檔案時的時間

---

# SupEditor

A timing editor for Blu-ray PGS (`.sup`). The Qt (PySide6) window shows each caption's time and bitmap, and changes times without recompressing the picture. The interface switches between Traditional Chinese and English.

These subtitles are bitmaps, not text. The preview next to the list is the caption.

## Run

The standalone program is `dist\SupEditor.exe`. Double-click it, or point the `.sup` "Open with" association at that exe. A path passed as the first argument opens directly.

From source: double-click `啟動.bat`, or run `python main.py`. This needs Python 3.14 and PySide6 (`pip install -r requirements.txt`).

Rebuild the exe:

```
python -m PyInstaller --noconfirm --clean SupEditor.spec
```

Switch language from the Language menu. The choice is remembered. Before a choice is saved, a Chinese system locale uses Traditional Chinese and every other locale uses English.

## What lossless means

On save, every bitmap (ODS), palette (PDS), and position (PCS/WDS) is written back unchanged. Only the PTS and DTS fields in the 13-byte segment header change (90 kHz, the same clock BDSup2Sub uses).

mkvmerge reads that header time, so a muxed MKV uses the times you wrote into the `.sup`.

If two captions share one timestamp and you move the earlier end forward, the editor inserts a bitmap-free clear (PCS + empty WDS + END) so the next caption stays where it is.

## What you can do

- See start, end, duration, and where the bitmap sits on the frame
- Edit one line's start or end, or nudge by ±0.1 s / ±1 s
- Shift every caption, or shift from the selected caption onward
- Scale times by a frame-rate change (for example 23.976 → 25 multiplies by 23.976/25)
- Show only forced captions
- Revert one line, or every line, to the times in the opened file
