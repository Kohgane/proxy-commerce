# 몰테일 고객행 송장 발신기

이 Windows 발신기는 사용자가 확인한 두 CSV에서 단일 신청 건을 대조한다. 몰테일을 자동 조회하지 않는다. 쿠팡·스마트스토어·WooCommerce 주문은 대상에서 제외한다. Shopify 주문을 먼저 주문 관리에 동기화한다.

## 설치와 연결 확인

Windows 사용자별로 %LOCALAPPDATA%\GogaBridge\Forwarder에 forwarder_sender.py를 놓는다. 전용 키는 같은 폴더의 webhook.dpapi에 Windows 사용자 범위의 ConvertFrom-SecureString으로 암호화해 보관한다. 키를 인자나 CSV에 넣지 않는다. 키가 변경됐거나 계정이 바뀌면 다시 설정한다.

```powershell
$sender = Join-Path $env:LOCALAPPDATA 'GogaBridge\Forwarder\forwarder_sender.py'
python -I -X utf8 $sender probe
```

probe는 운영 서버에 빈 JSON만 보내 인증과 단일 수량 전용 경로를 확인한다. authenticated인 경우에만 진행한다.

## 입력과 대조

CSV는 UTF-8로 저장하고 송장번호는 앞자리 0을 보존한다. 주문·수취인 대조는 원장에서 수행한다. 이름, 주소, 통관번호는 파일에 넣지 않는다.

- 주문 매핑의 첫 줄은 `malltail_id,marketplace,order_id,sku,quantity`이다. 몰테일 신청번호, shopify, Shopify 숫자 주문 ID, SKU, 1을 사용한다.
- 출고 자료의 첫 줄은 `malltail_id,sku,quantity,carrier,tracking_number,stage`이다. 택배사는 cj 또는 hanjin으로 적는다. 고객행 국내 택배 인수와 배송중 상태를 직접 확인한 뒤에만 domestic_in_transit으로 지정한다. 창고행, 해외 발송, 항공 선적 대기, 분리·합배송은 제외한다.
- 두 파일에 일치하는 신청번호와 SKU가 한 건씩 있어야 한다. 두 자료를 같은 추정값으로 채우지 않는다.

```powershell
python -I -X utf8 $sender preview --mapping orders.csv --outbound shipments.csv --ref $applicationId
```

실제 전송은 원장과 택배사에서 해당 주문, 수취인, 송장, 미발송 상태를 다시 확인하고 전송 권한이 있는 경우에만 preview를 send로 바꾸고 --confirmed-domestic-handoff를 붙인다. 발신기는 싱가포르 운영 서버의 /webhook/forwarder/tracking/single 한 곳에만 전송한다. 서버는 주문 원장과 Shopify 원주문에서 같은 SKU 1개만 확인되고, 미출고 상태에 출고 이력이 비어 있으며, 단일 출고 묶음에 그 상품 1개만 남아 있을 때 전송한다. 일부 출고나 수량 변경 건은 판매자센터에서 확인한다.

## 복구

시도 전에 주문·신청번호·송장 식별값의 해시를 sent.sqlite3에 기록한다. 같은 PC 사용자에서 다시 전송할 수 없다. 다른 PC로 재시도하거나 기록을 삭제하지 않는다. unknown_do_not_resend이면 Shopify와 주문 관리의 송장 재조회를 사용한다. not_sent_review는 미전송 사유를 확인한다. approved_check_records는 주문 관리와 시트, approved_check_notification은 알림을 점검한다. already_registered는 이미 등록된 송장이다. 재전송으로 저장이나 알림을 복구하지 않는다.
