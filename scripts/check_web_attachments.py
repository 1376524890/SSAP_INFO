"""Run from the platform root with python -m scripts.check_web_attachments URL --minimum 13.

Read actual attachments without submitting tickets or publishing material.
"""
import argparse
from io import BytesIO
from urllib.parse import urljoin

from fastapi import UploadFile

import campus.crawler as campus_crawler
import campus.intake as campus_intake


def main():
    parser = argparse.ArgumentParser(description="检查指定网页的同站文档下载与正文提取")
    parser.add_argument('url')
    parser.add_argument('--minimum', type=int, default=1)
    args = parser.parse_args()
    url = campus_crawler.canonical(args.url)
    files = {}
    campus_intake.read_url(url, attachments=files)
    print(f'发现 {len(files)} 份文档')
    if len(files) < args.minimum:
        raise ValueError(f'预期至少 {args.minimum} 份文档')
    for link, name in files.items():
        print(f'正在读取 {name}', flush=True)
        data, _ = campus_crawler.fetch(link, urljoin(url, '/'), referer=url)
        _, _, text = campus_intake.read_upload(UploadFile(BytesIO(data), filename=name))
        print(f'{len(data)} 字节，提取正文 {len(text)} 个字符')


if __name__ == '__main__':
    main()
