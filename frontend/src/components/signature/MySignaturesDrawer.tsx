'use client'

// 顶栏头像菜单里「我发起的签字」的抽屉：里面是跨业务的签字列表（MySignaturesList）。
// TopNav 位于任何 QueryClientProvider 之外，这里自带一份供列表使用。

import { Drawer } from 'antd'
import { MySignaturesList } from './MySignaturesList'
import { SignatureQueryProvider } from './SignatureQueryProvider'
import styles from './signature.module.css'

interface Props {
  open: boolean
  onClose: () => void
}

export function MySignaturesDrawer({ open, onClose }: Props) {
  return (
    <SignatureQueryProvider>
      <Drawer
        title={(
          <div className={styles.drawerTitle}>
            <span className={styles.seal} aria-hidden="true">签</span>
            <span className={styles.titleText}>
              <h2 className={styles.drawerHeading}>我发起的签字</h2>
              <p className={styles.drawerSubtitle}>
                跨业务签署记录，最新发起在前。点开记录查看签名与设备校验。
              </p>
            </span>
          </div>
        )}
        open={open}
        onClose={onClose}
        size={880}
        destroyOnHidden
        closable={{ placement: 'end' }}
        classNames={{
          header: styles.drawerHeader,
          title: styles.drawerTitleWrap,
          body: styles.drawerBody,
        }}
      >
        <MySignaturesList />
      </Drawer>
    </SignatureQueryProvider>
  )
}
