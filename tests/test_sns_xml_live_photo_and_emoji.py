"""Live photos and comment sticker emojis come from the post XML in standalone mode (fork)."""

from __future__ import annotations

from wechat_decrypt_tool.agent_api.tools.moments import render_post
from wechat_decrypt_tool.routers.sns import _parse_timeline_xml
from wechat_decrypt_tool.sns_export_service import _live_photo_token

CLIP_URL = "http://snsvideo.c2c.wechat.com/102/20202/stodownload?encfilekey=x&amp;token=clip-token&amp;idx=1"

XML = f"""<TimelineObject>
  <username>wxid_author</username>
  <createTime>1700000000</createTime>
  <contentDesc>synthetic</contentDesc>
  <ContentObject>
    <type>1</type>
    <mediaList>
      <media>
        <id>m1</id><type>2</type><sub_type>0</sub_type>
        <url type="1" md5="aa" token="still-token" key="still-key" enc_idx="1">http://mmsns.c2c.wechat.com/mmsns/still/0</url>
        <thumb type="1" token="thumb-token" key="thumb-key" enc_idx="1">http://mmsns.c2c.wechat.com/mmsns/still/150</thumb>
        <size width="1080" height="1440" totalSize="1000" />
        <enc key="0">1</enc>
        <LivePhoto>
          <liveMedia>
            <id>lm1</id><type>6</type><subType>0</subType>
            <url type="1" md5="bb">{CLIP_URL}</url>
            <thumb type="1">http://vweixinthumb.tc.qq.com/150/20250/snsvideodownload?encfilekey=y</thumb>
            <enc key="4242">1</enc>
            <size width="720" height="960" totalSize="500000" />
            <videoDuration>2.5</videoDuration>
          </liveMedia>
        </LivePhoto>
      </media>
      <media>
        <id>m2</id><type>2</type>
        <url type="1" token="t2" key="k2">http://mmsns.qpic.cn/mmsns/plain/0</url>
      </media>
    </mediaList>
  </ContentObject>
  <LocalExtraInfo>
    <like_user_list>
      <user_comment><username>wxid_liker</username><nickname>Liker</nickname><type>1</type></user_comment>
    </like_user_list>
    <comment_user_list>
      <user_comment>
        <username>wxid_a</username><nickname>A</nickname><type>2</type><b_deleted>0</b_deleted>
        <comment_id>1</comment_id>
        <emojilist>
          <emojiinfo>
            <md5>e0md5</md5><width>240</width><height>240</height><size>1234</size>
            <sns_emoji_data>
              <url>http://wxapp.tc.qq.com/262/20304/stodownload?m=e0md5&amp;filekey=f</url>
              <encrypt_url>http://wxapp.tc.qq.com/262/20304/stodownload?m=enc</encrypt_url>
              <aes_key>00112233</aes_key>
              <extern_url>http://vweixinf.tc.qq.com/110/20402/stodownload?m=ext</extern_url>
              <extern_md5>extmd5</extern_md5>
            </sns_emoji_data>
          </emojiinfo>
        </emojilist>
      </user_comment>
      <user_comment>
        <username>wxid_b</username><nickname>B</nickname><type>2</type><b_deleted>0</b_deleted>
        <comment_id>2</comment_id><content>hello</content>
      </user_comment>
    </comment_user_list>
  </LocalExtraInfo>
</TimelineObject>"""


def test_live_photo_clip_is_parsed_from_live_media():
    post = _parse_timeline_xml(XML, "wxid_author")
    live, plain = post["media"]
    assert live["livePhoto"] == {
        "url": "http://snsvideo.c2c.wechat.com/102/20202/stodownload?encfilekey=x&token=clip-token&idx=1",
        "thumb": "http://vweixinthumb.tc.qq.com/150/20250/snsvideodownload?encfilekey=y",
        "key": "4242",
        "token": "",
        "id": "lm1",
        "size": {"width": "720", "height": "960", "totalSize": "500000"},
        "videoDuration": "2.5",
    }
    # The still image keeps its own URL and credentials; the clip's <url> is not mistaken for them.
    assert live["url"] == "http://mmsns.c2c.wechat.com/mmsns/still/0"
    assert live["urlAttrs"]["token"] == "still-token"
    assert "livePhoto" not in plain


def test_live_photo_clip_never_takes_the_still_image_token():
    post = _parse_timeline_xml(XML, "wxid_author")
    media = post["media"][0]
    assert _live_photo_token(media["livePhoto"], media) == ""
    bare = dict(media["livePhoto"], url="http://snsvideo.c2c.wechat.com/x/stodownload?encfilekey=x")
    assert _live_photo_token(bare, media) == "still-token"


def test_sticker_only_comment_is_kept_with_its_emoji():
    post = _parse_timeline_xml(XML, "wxid_author")
    sticker, text = post["comments"]
    assert sticker["content"] == "" and sticker["username"] == "wxid_a"
    assert sticker["emojis"] == [
        {
            "md5": "e0md5",
            "url": "http://wxapp.tc.qq.com/262/20304/stodownload?m=e0md5&filekey=f",
            "encryptUrl": "http://wxapp.tc.qq.com/262/20304/stodownload?m=enc",
            "externUrl": "http://vweixinf.tc.qq.com/110/20402/stodownload?m=ext",
            "externMd5": "extmd5",
            "thumbUrl": "",
            "aesKey": "00112233",
            "width": 240,
            "height": 240,
        }
    ]
    assert text["content"] == "hello" and text["emojis"] == []
    assert post["likes"] == ["wxid_liker"]  # the like list is unchanged


def test_agent_text_shows_sticker_comments():
    post = _parse_timeline_xml(XML, "wxid_author")
    post.update({"id": "1", "displayName": "Author"})
    rendered = render_post(post)
    assert "comment A: [表情]" in rendered
    assert "comment B: hello" in rendered
