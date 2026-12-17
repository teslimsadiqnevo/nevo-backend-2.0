"""The ops media dashboard: server-rendered HTML in Nevo's brand, no JavaScript.

Pages are plain strings built from the media usage report. Charts are SVG
drawn here, so the page needs no script and its Content-Security-Policy can
stay strict. Every value that came from the database goes through ``escape``.
"""
