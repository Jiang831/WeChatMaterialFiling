"""Evidence summary, never an authorization to enable collection."""
import argparse, json
from pathlib import Path
import foundation as f

def summarize(content,media):
    if any(x.get('anchor')!=f.ANCHOR for x in (content,media)):
        raise ValueError('ANCHOR_MISMATCH')
    if content.get('batch')!='A6_MEDIA_CONTENT_EQUIVALENCE' or content.get('status')!='DIAGNOSTIC_COLLECTED':
        raise ValueError('CONTENT_REPORT_INVALID')
    if media.get('status')!='SAMPLE_COLLECTED' or media.get('upstream')!='1.3.0.1':
        raise ValueError('MEDIA_REPORT_INVALID')
    image=content.get('jpeg_structure',{}); pixels=content.get('jpeg_pixels',{})
    samples=media.get('sample',{}).get('samples',{}); file=samples.get('file',{}); e=file.get('evidence',{})
    video=content.get('video_frame_comparison',{}).get('video_wechat_vs_video_extracted',{}); dec=content.get('video_full_decode',{})
    return {'anchor':f.ANCHOR,'version':f.VERSION,'scope':'review_only_not_authorization',
        'image_first_frame_rgb_equal':pixels.get('rgb_byte_hash_equal') is True,
        'image_metadata_only_reported':image.get('metadata_only_difference') is True,
        'image_orientation_verified':pixels.get('orientation_applied') is True,
        'image_byte_exact':content.get('image',{}).get('sha256_match') is True,
        'video_full_decode_reported':dec.get('video_extracted')=='DECODE_COMPLETED',
        'video_sample_similarity_only':video.get('status')=='SAMPLED_SIMILARITY_ONLY',
        'video_reference_exact':content.get('video_sha256_matches',{}).get('wechat_vs_extracted') is True,
        'attachment_sample_exact':file.get('status')=='sample_verified' and all(e.get(k) is True for k in ('reference_sha256_match','reference_matches_message_md5','extracted_matches_message_md5','extracted_matches_message_size')),
        'media_report_version':media.get('version'),'a6_live_candidate_evidence':str(media.get('version','')).endswith('-A6') and isinstance(samples.get('video',{}).get('evidence',{}).get('alternate_video_lookup'),dict),
        'production_gate':'BLOCKED','cursor_committed':False}

def main():
    p=argparse.ArgumentParser();p.add_argument('content',type=Path);p.add_argument('media',type=Path);a=p.parse_args()
    print(json.dumps(summarize(f.load(a.content),f.load(a.media)),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
